#!/usr/bin/env python3
"""SamDesk server: the public entrance, in its own container.

Runs as the ``server`` service in ``source/docker-compose.yml``. One process
does two jobs: it receives GitHub webhooks on ``127.0.0.1:8090`` and it runs
ngrok, which forwards one public https name to that port and nothing else.
Nothing is published on the host. Selkies, Redis, and the video port live in
another container and are not behind the tunnel.

It is neither the Engine, the Supervisor, nor the canvas. It does not import
them, and they do not import it. Standard library only.

Routes:

- ``GET /health`` answers ``{"ok": true, "service": "samdesk-server"}``.
- ``POST /github/webhook`` checks ``X-Hub-Signature-256`` against
  ``GITHUB_WEBHOOK_SECRET``. 503 without the secret, 401 for a bad signature.
- ``/mcp`` is 401 until a remote credential exists.

Secrets arrive as files under ``SAMDESK_SECRETS_DIR``, never as environment
variables. ``NGROK_AUTHTOKEN`` goes to the ngrok process alone.

What the server leaves in ``SERVER_DATA_DIR`` (``/data``, the host's
``output/ingress/``):

- ``pull-requests.jsonl`` -- a signed ``pull_request`` as
  ``{event, delivery, body}``, one JSON object per line. ``body`` is the GitHub
  object. The shape is ``samdesk_contracts.json_cable.packet``;
  ``tests/test_ingress.py`` checks the two stay in step. Ping and every other
  event stay out of this file.
- ``events.jsonl`` -- the few fields a later pulse needs, never the raw body.
- ``state.json`` -- ``public_url`` once ngrok reports one, and ``error`` when
  it cannot. The launchers read this to tell the operator.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

HOST = "127.0.0.1"
PORT = int(os.environ.get("SERVER_PORT", "8090"))
NGROK_API = "http://127.0.0.1:4040/api/tunnels"
NGROK_CONFIG = os.environ.get("NGROK_CONFIG", "/etc/samdesk/ngrok.yml")
DATA_DIR = Path(os.environ.get("SERVER_DATA_DIR", "/data"))
SECRETS_DIR = os.environ.get("SAMDESK_SECRETS_DIR", "/run/secrets")

HEALTH_PATH = "/health"
WEBHOOK_PATH = "/github/webhook"
MCP_PREFIX = "/mcp"
SERVICE = "samdesk-server"
WEBHOOK_SECRET_NAME = "GITHUB_WEBHOOK_SECRET"
NGROK_TOKEN_NAME = "NGROK_AUTHTOKEN"

PULL_REQUESTS_NAME = "pull-requests.jsonl"
EVENTS_NAME = "events.jsonl"
STATE_NAME = "state.json"
POLL_SECONDS = 2.0
RETRY_FIRST_SECONDS = 5.0
RETRY_MAX_SECONDS = 60.0
MAX_BODY = 25 * 1024 * 1024  # GitHub caps a delivery at 25 MB
REQUEST_TIMEOUT = 30.0  # seconds a client may stall on the socket


def route(
    method: str,
    path: str,
    signature: str,
    body: bytes,
    webhook_secret: str,
) -> tuple[int, bytes]:
    """Answer one request. The body is never copied into the response."""
    clean = path.split("?", 1)[0].rstrip("/") or "/"
    if method == "GET" and clean == HEALTH_PATH:
        payload = json.dumps({"ok": True, "service": SERVICE}).encode("utf-8")
        return 200, payload
    if method == "POST" and clean == WEBHOOK_PATH:
        if not webhook_secret:
            return 503, b"GITHUB_WEBHOOK_SECRET is not set\n"
        if not signature_ok(body, signature, webhook_secret):
            return 401, b"bad signature\n"
        return 204, b""
    if clean == MCP_PREFIX or clean.startswith(MCP_PREFIX + "/"):
        return 401, b"remote credential required\n"
    return 404, b"\n"


def signature_ok(body: bytes, header: str, secret: str) -> bool:
    """True when ``header`` is the GitHub HMAC of ``body``."""
    given = (header or "").strip()
    if not given.startswith("sha256=") or not secret:
        return False
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    expected = "sha256=" + digest
    # Bytes, not str: compare_digest raises TypeError on a non-ASCII str, and a
    # hostile header must be a 401, not an unhandled exception.
    return hmac.compare_digest(
        given.encode("utf-8", "replace"), expected.encode("utf-8")
    )


def read_secret(name: str, folder: str = "") -> str:
    """The secret from its file, or empty. Whitespace around it is dropped."""
    try:
        return (Path(folder or SECRETS_DIR) / name).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""


# --- ngrok ------------------------------------------------------------------


def ngrok_argv(port: int, domain: str = "", config: str = NGROK_CONFIG) -> list[str]:
    """Command that publishes only the receiver's port."""
    argv = [
        "ngrok",
        "http",
        f"{HOST}:{port}",
        "--config",
        config,
        "--log",
        "stdout",
        "--log-format",
        "json",
        "--inspect=false",
    ]
    chosen = (domain or "").strip()
    if chosen:
        argv.extend(["--domain", chosen])
    return argv


def ngrok_env(token: str) -> dict[str, str]:
    """Environment for ngrok: a path to find libraries and the one credential."""
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")}
    if token:
        env["NGROK_AUTHTOKEN"] = token
    return env


REDACTED_TOKEN = "[redacted:NGROK_AUTHTOKEN]"
# ngrok spells its log levels "eror" and "crit"; "error" is accepted too.
_FAILURE_LEVEL = re.compile(r'"lvl"\s*:\s*"(?:eror|error|crit)"')
_NGROK_CODE = re.compile(r"ERR_NGROK_\d+")
# An authtoken ngrok refuses: ERR_NGROK_105 (malformed) and ERR_NGROK_107 (rejected).
_BAD_TOKEN_CODES = ("ERR_NGROK_105", "ERR_NGROK_107")


def redact_token(line: str, token: str) -> str:
    """``line`` with the authtoken value replaced. The rest of the line stays readable."""
    if not token:
        return line or ""
    return (line or "").replace(token, REDACTED_TOKEN)


def ngrok_failure(line: str) -> str:
    """A short reason from one ngrok log line, or empty when the line is not a failure.

    The result is built here, never copied from the line, so whatever ngrok
    printed (a token, a URL) cannot reach ``state.json`` or the console.
    """
    text = line or ""
    found = _NGROK_CODE.search(text)
    if found is None and _FAILURE_LEVEL.search(text) is None:
        return ""
    if "too old" in text:
        return "ngrok agent is too old; rebuild the server image"
    code = found.group(0) if found else ""
    if code in _BAD_TOKEN_CODES:
        return f"ngrok rejected NGROK_AUTHTOKEN ({code}); check the token"
    if code:
        return f"ngrok failed ({code})"
    return "ngrok failed to open a tunnel"


def tunnel_url(url: str, domain: str = "") -> str:
    """A tunnel address. Signup and terms links are not one."""
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host:
        return ""
    if host == "ngrok.com" or host.endswith(".ngrok.com"):
        return ""
    suffixes = (
        ".ngrok-free.app",
        ".ngrok-free.dev",
        ".ngrok.io",
        ".ngrok.app",
        ".ngrok.dev",
    )
    reserved = (domain or "").lower().split("://")[-1].split("/")[0]
    if host.endswith(suffixes) or (reserved and host == reserved):
        return parsed.scheme + "://" + host
    return ""


def tunnel_url_from_api(payload: object, domain: str = "") -> str:
    """The https address in the ngrok agent's tunnel list."""
    if not isinstance(payload, dict):
        return ""
    tunnels = payload.get("tunnels")
    if not isinstance(tunnels, list):
        return ""
    for item in tunnels:
        if not isinstance(item, dict):
            continue
        found = tunnel_url(str(item.get("public_url") or ""), domain)
        if found:
            return found
    return ""


# --- what the launchers read --------------------------------------------------

_state: dict[str, object] = {"port": PORT, "public_url": "", "error": ""}
_state_lock = threading.Lock()


def write_state(state: dict[str, object], folder: Path | None = None) -> None:
    path = (folder or DATA_DIR) / STATE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def update_state(**changes: object) -> None:
    """Change fields of the state and write it out when something differs."""
    with _state_lock:
        before = dict(_state)
        _state.update(changes)
        if _state != before:
            write_state(_state)


# --- deliveries ---------------------------------------------------------------


def pull_request_packet(event: str, delivery: str, raw: bytes) -> dict[str, object] | None:
    """``{event, delivery, body}`` for a ``pull_request`` delivery, else ``None``."""
    if (event or "").strip() != "pull_request":
        return None
    token = (delivery or "").strip()
    if not token:
        return None
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(body, dict):
        return None
    return {"event": "pull_request", "delivery": token, "body": body}


def event_record(event: str, raw: bytes) -> dict[str, object]:
    """The fields a later pulse needs. The raw body is not kept."""
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    pull = payload.get("pull_request")
    pull = pull if isinstance(pull, dict) else {}
    base = pull.get("base")
    base = base if isinstance(base, dict) else {}
    return {
        "event": event,
        "action": payload.get("action"),
        "number": payload.get("number"),
        "merged": pull.get("merged"),
        "base": base.get("ref"),
    }


def _append(path: Path, record: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def remember_delivery(event: str, delivery: str, raw: bytes, folder: Path | None = None) -> None:
    """Record one signed delivery under ``folder`` (the data directory by default)."""
    target = folder or DATA_DIR
    _append(target / EVENTS_NAME, event_record(event, raw))
    packet = pull_request_packet(event, delivery, raw)
    if packet is not None:
        _append(target / PULL_REQUESTS_NAME, packet)


def content_length(header: str | None) -> int | None:
    """The declared body size, ``0`` when absent, or ``None`` when it is not a plain count.

    Only ASCII digits count: no sign, no spaces inside, no ``0x``, no unicode
    digits. A value past ``MAX_BODY`` is returned as is so the caller can 413.
    """
    value = (header or "").strip()
    if not value:
        return 0
    if not (value.isascii() and value.isdigit()):
        return None
    if len(value) > 12:  # far past MAX_BODY; also keeps int() cheap
        return MAX_BODY + 1
    return int(value)


class _Handler(BaseHTTPRequestHandler):
    webhook_secret = ""
    # Applied to the connection socket: a client that stalls mid-header or
    # mid-body frees its thread instead of holding it open forever.
    timeout = REQUEST_TIMEOUT

    def log_message(self, fmt: str, *args: object) -> None:
        _ = fmt, args

    def _refuse(self, status: int) -> None:
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    def _serve(self) -> None:
        length = content_length(self.headers.get("Content-Length"))
        if length is None:
            self._refuse(400)
            return
        if length > MAX_BODY:
            self._refuse(413)
            return
        try:
            body = self.rfile.read(length) if length else b""
        except OSError:  # includes the socket timeout
            self._refuse(408)
            return
        status, payload = route(
            self.command,
            self.path,
            self.headers.get("X-Hub-Signature-256") or "",
            body,
            type(self).webhook_secret,
        )
        if status == 204:
            remember_delivery(
                self.headers.get("X-GitHub-Event") or "",
                self.headers.get("X-GitHub-Delivery") or "",
                body,
            )
        self.send_response(status)
        if payload:
            self.send_header("Content-Type", "application/json" if payload[:1] == b"{" else "text/plain")
            self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802 -- stdlib name
        self._serve()

    def do_POST(self) -> None:  # noqa: N802 -- stdlib name
        self._serve()


# --- the tunnel's life --------------------------------------------------------


def _public_url_from_agent(domain: str) -> str:
    try:
        with urllib.request.urlopen(NGROK_API, timeout=1.5) as response:  # noqa: S310 -- fixed loopback address
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, json.JSONDecodeError, TimeoutError):
        return ""
    return tunnel_url_from_api(payload, domain)


def watch_tunnel(domain: str) -> None:
    """Keep the state's ``public_url`` equal to what the ngrok agent reports.

    A launcher clears ``state.json`` before it starts the stack, so the file is
    written again whenever it is missing.
    """
    while True:
        if not (DATA_DIR / STATE_NAME).exists():
            with _state_lock:
                write_state(_state)
        url = _public_url_from_agent(domain)
        update_state(public_url=url)
        if url:
            update_state(error="")
        time.sleep(POLL_SECONDS)


def run_ngrok(token: str, domain: str) -> None:
    """Keep ngrok running. Without an authtoken it is not started."""
    if not token:
        reason = "NGROK_AUTHTOKEN is not set; there is no public tunnel"
        update_state(error=reason)
        print(reason, flush=True)
        return
    delay = RETRY_FIRST_SECONDS
    while True:
        started = time.time()
        process = subprocess.Popen(  # noqa: S603 -- fixed argv
            ngrok_argv(PORT, domain),
            env=ngrok_env(token),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        if process.stdout is not None:
            for line in process.stdout:
                # Redact the value, keep the line: an invalid-token failure
                # (ERR_NGROK_105 / 107) mentions the authtoken and must still
                # reach ngrok_failure.
                failure = ngrok_failure(redact_token(line, token))
                if failure:
                    update_state(error=failure)
                    print(failure, flush=True)
        process.wait()
        update_state(public_url="")
        if time.time() - started > RETRY_MAX_SECONDS:
            delay = RETRY_FIRST_SECONDS
        time.sleep(delay)
        delay = min(delay * 2, RETRY_MAX_SECONDS)


def serve() -> int:
    """Bind the receiver and start the tunnel. Blocks until stopped."""
    _Handler.webhook_secret = read_secret(WEBHOOK_SECRET_NAME)
    if not _Handler.webhook_secret:
        print("GITHUB_WEBHOOK_SECRET is not set; webhook deliveries are refused", flush=True)
    domain = os.environ.get("NGROK_DOMAIN", "").strip()
    write_state(_state)
    try:
        server = ThreadingHTTPServer((HOST, PORT), _Handler)
    except OSError as exc:
        print(f"could not bind {HOST}:{PORT}: {exc}", file=sys.stderr, flush=True)
        return 1
    threading.Thread(target=watch_tunnel, args=(domain,), daemon=True).start()
    threading.Thread(
        target=run_ngrok, args=(read_secret(NGROK_TOKEN_NAME), domain), daemon=True
    ).start()
    print(f"server listening on {HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(serve())
