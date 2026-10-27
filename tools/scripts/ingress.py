#!/usr/bin/env python3
"""Host entrance for GitHub and remote callers.

ngrok runs on this computer, not in the canvas image. It forwards one public
https name to 127.0.0.1:8090. Selkies (8082), Redis (6379), and the video
port stay on loopback and are not part of the tunnel.

    python tools/scripts/ingress.py start
    python tools/scripts/ingress.py stop

``up.py``, ``launch.py``, and ``down.py`` call the same commands. The canvas
still starts when the tunnel cannot.

Secrets, from 1Password, never from the shell:

- ``NGROK_AUTHTOKEN`` — ngrok account. Without it, ngrok uses a token already
  saved in its own config on this computer, if there is one.
- ``GITHUB_WEBHOOK_SECRET`` — checks ``X-Hub-Signature-256``. Unsigned
  deliveries are refused.

A reserved name is optional. Put ``{"domain": "bar.ngrok.dev"}`` in
``ngrok.json`` inside this computer's SamDesk config folder. Without it,
ngrok assigns a new name each start. The GitHub hook is not edited from here.

A signed ``pull_request`` is appended whole to
``metrics/ingress/pull-requests.jsonl`` (``event``, ``delivery``, and the
GitHub object as ``body``). ``ping`` is not a packet. A failed signature is
not a packet. The short line under the config folder stays a separate note.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Mapping

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "source" / "SamDesk-Contracts"))

from samdesk_contracts.paths import pull_requests_path  # noqa: E402
from samdesk_contracts.secret_store import config_dir, resolve_launch_secrets  # noqa: E402
from samdesk_contracts.secrets import looks_like_credential  # noqa: E402

HOST = "127.0.0.1"
PORT = 8090
HEALTH_PATH = "/health"
WEBHOOK_PATH = "/github/webhook"
MCP_PREFIX = "/mcp"
STATE_NAME = "ingress.json"
DOMAIN_NAME = "ngrok.json"
LOG_NAME = "ingress.log"
SERVICE = "samdesk-ingress"

HOST_SECRETS = ("NGROK_AUTHTOKEN", "GITHUB_WEBHOOK_SECRET")

_CREATE_NEW_PROCESS_GROUP = 0x00000200
_DETACHED_PROCESS = 0x00000008
_CREATE_NO_WINDOW = 0x08000000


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
    if len(given) != len(expected):
        return False
    return hmac.compare_digest(given, expected)


def ngrok_argv(binary: str, port: int, domain: str = "") -> list[str]:
    """Command that publishes only the ingress port."""
    argv = [
        binary,
        "http",
        f"{HOST}:{port}",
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


def find_ngrok() -> str | None:
    """The ngrok program on this computer, including a WinGet install not yet on PATH."""
    found = shutil.which("ngrok")
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA", "")
    if not local:
        return None
    link = Path(local) / "Microsoft" / "WinGet" / "Links" / "ngrok.exe"
    if link.is_file():
        return str(link)
    packages = Path(local) / "Microsoft" / "WinGet" / "Packages"
    if not packages.is_dir():
        return None
    matches = sorted(packages.glob("Ngrok.Ngrok*/ngrok.exe"))
    if not matches:
        return None
    return str(matches[0])


def reserved_domain() -> str:
    """Domain from this computer's ``ngrok.json``, or empty."""
    path = config_dir() / DOMAIN_NAME
    if not path.is_file():
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if not isinstance(data, dict):
        return ""
    return str(data.get("domain") or "").strip()


def _state_path() -> Path:
    return config_dir() / STATE_NAME


def _log_path() -> Path:
    return config_dir() / LOG_NAME


def _read_state() -> dict[str, object]:
    path = _state_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_state(state: Mapping[str, object]) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(dict(state), indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _log(line: str) -> None:
    path = _log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line.rstrip() + "\n")


def _health_ok() -> bool:
    try:
        with urllib.request.urlopen(
            f"http://{HOST}:{PORT}{HEALTH_PATH}", timeout=0.5
        ) as response:
            if response.status != 200:
                return False
            data = json.loads(response.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, json.JSONDecodeError, TimeoutError):
        return False
    return isinstance(data, dict) and data.get("service") == SERVICE


def _ngrok_env(token: str) -> dict[str, str]:
    """Environment for the ngrok process: one credential, the authtoken."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not looks_like_credential(key)
    }
    if token:
        env["NGROK_AUTHTOKEN"] = token
    return env


def tunnel_url_from_api(payload: object) -> str:
    """The https address from ngrok's local tunnel list."""
    if not isinstance(payload, dict):
        return ""
    tunnels = payload.get("tunnels")
    if not isinstance(tunnels, list):
        return ""
    for item in tunnels:
        if not isinstance(item, dict):
            continue
        found = tunnel_url(str(item.get("public_url") or ""))
        if found:
            return found
    return ""


def _public_url_from_agent() -> str:
    """Ask the ngrok agent on this computer. Its log is buffered when piped."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:4040/api/tunnels", timeout=0.5) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, json.JSONDecodeError, TimeoutError):
        return ""
    return tunnel_url_from_api(payload)


def _note_public_url(url: str) -> None:
    state = _read_state()
    state["public_url"] = url
    _write_state(state)
    _log(f"public url {url}")


def _watch_ngrok(process: subprocess.Popen[str]) -> None:
    stream = process.stdout
    if stream is None:
        return
    for line in stream:
        text = line.strip()
        if not text or "authtoken" in text.lower():
            continue
        url = _url_from_log(text)
        if url:
            _note_public_url(url)
        else:
            failure = ngrok_failure(text)
            if failure:
                state = _read_state()
                state["ngrok_error"] = failure
                _write_state(state)
                _log(failure)
    state = _read_state()
    if not str(state.get("public_url") or ""):
        state["ngrok"] = "down"
        _write_state(state)


def ngrok_failure(line: str) -> str:
    """A short reason from one ngrok log line, or empty when the line is not a failure."""
    text = line or ""
    if "ERR_NGROK" not in text and '"lvl":"error"' not in text and '"lvl":"crit"' not in text:
        return ""
    if "too old" in text:
        return "ngrok agent is too old; run ngrok update"
    code = ""
    for part in text.replace(",", " ").replace(":", " ").split():
        if part.startswith("ERR_NGROK"):
            code = part.strip("\"'")
            break
    if code:
        return f"ngrok failed ({code})"
    return "ngrok failed to open a tunnel"


def tunnel_url(url: str, domain: str = "") -> str:
    """A tunnel address. Signup and terms links in ngrok's log are not one."""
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


def _url_from_log(line: str) -> str:
    found = ""
    try:
        data = json.loads(line)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict):
        found = str(data.get("url") or "")
    if not found:
        marker = "https://"
        start = line.find(marker)
        if start >= 0:
            end = start + len(marker)
            while end < len(line) and line[end] not in " \"',}":
                end += 1
            found = line[start:end]
    return tunnel_url(found, reserved_domain())


_PACKET_LOCK = threading.Lock()


def pull_request_packet(event: str, delivery: str, body: bytes) -> dict | None:
    """One packet for a ``pull_request`` object. ``ping`` and other events are not."""
    if (event or "").strip() != "pull_request":
        return None
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    return {
        "event": "pull_request",
        "delivery": delivery or "",
        "body": payload,
    }


def append_pull_request(
    event: str,
    delivery: str,
    body: bytes,
    path: Path | None = None,
) -> bool:
    """Append one packet. Returns false when this delivery is not a packet."""
    packet = pull_request_packet(event, delivery, body)
    if packet is None:
        return False
    dest = pull_requests_path() if path is None else path
    line = json.dumps(packet, ensure_ascii=False) + "\n"
    with _PACKET_LOCK:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("a", encoding="utf-8") as handle:
            handle.write(line)
    return True


def _remember_delivery(event: str, body: bytes) -> None:
    """Keep the fields a later pulse needs. The raw body is not stored."""
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    pull = payload.get("pull_request")
    pull = pull if isinstance(pull, dict) else {}
    base = pull.get("base")
    base = base if isinstance(base, dict) else {}
    record = {
        "event": event,
        "action": payload.get("action"),
        "number": payload.get("number"),
        "merged": pull.get("merged"),
        "base": base.get("ref"),
    }
    path = config_dir() / "ingress-events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")


class _Handler(BaseHTTPRequestHandler):
    webhook_secret = ""
    # Tests point this at a temporary file. Production uses the metrics path.
    pulls_path: Path | None = None

    def log_message(self, fmt: str, *args: object) -> None:
        _ = fmt, args

    def _serve(self) -> None:
        length = int(self.headers.get("Content-Length") or "0")
        body = self.rfile.read(length) if length else b""
        status, payload = route(
            self.command,
            self.path,
            self.headers.get("X-Hub-Signature-256") or "",
            body,
            type(self).webhook_secret,
        )
        if status == 204:
            event = self.headers.get("X-GitHub-Event") or ""
            _remember_delivery(event, body)
            append_pull_request(
                event,
                self.headers.get("X-GitHub-Delivery") or "",
                body,
                path=type(self).pulls_path,
            )
        self.send_response(status)
        if payload:
            self.send_header("Content-Type", "application/json" if payload[:1] == b"{" else "text/plain")
            self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        if payload:
            self.wfile.write(payload)

    def do_GET(self) -> None:  # noqa: N802 — stdlib name
        self._serve()

    def do_POST(self) -> None:  # noqa: N802 — stdlib name
        self._serve()


def serve() -> int:
    """Bind the loopback receiver and start ngrok. Blocks until stopped."""
    resolved = resolve_launch_secrets(HOST_SECRETS)
    for line in resolved.summary():
        _log(line)
    token = resolved.values.get("NGROK_AUTHTOKEN", "")
    _Handler.webhook_secret = resolved.values.get("GITHUB_WEBHOOK_SECRET", "")
    if not _Handler.webhook_secret:
        _log("GITHUB_WEBHOOK_SECRET is not set; webhook deliveries are refused")

    try:
        server = ThreadingHTTPServer((HOST, PORT), _Handler)
    except OSError as exc:
        _log(f"could not bind {HOST}:{PORT}: {exc}")
        return 1

    state: dict[str, object] = {
        "receiver_pid": os.getpid(),
        "port": PORT,
        "public_url": "",
        "ngrok": "pending",
    }
    _write_state(state)
    binary = find_ngrok()
    process: subprocess.Popen[str] | None = None
    if binary is None:
        state["ngrok"] = "missing"
        _write_state(state)
        _log("ngrok program not found; receiver is local only")
    else:
        argv = ngrok_argv(binary, PORT, reserved_domain())
        process = subprocess.Popen(
            argv,
            env=_ngrok_env(token),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        state["ngrok_pid"] = process.pid
        _write_state(state)
        import threading

        threading.Thread(target=_watch_ngrok, args=(process,), daemon=True).start()
        if not token:
            _log("NGROK_AUTHTOKEN is not set; ngrok will use its own config if it has one")

    try:
        server.serve_forever()
    finally:
        server.server_close()
        if process is not None and process.poll() is None:
            process.terminate()
    return 0


def _spawn_serve() -> None:
    script = str(Path(__file__).resolve())
    kwargs: dict[str, object] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            _CREATE_NEW_PROCESS_GROUP | _DETACHED_PROCESS | _CREATE_NO_WINDOW
        )
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen([sys.executable, script, "serve"], **kwargs)  # noqa: S603 — this file


def start() -> list[str]:
    """Start the receiver and tunnel unless they are already up. Never raises."""
    try:
        return _start()
    except Exception as exc:  # noqa: BLE001 — the canvas still has to start
        return [f"ingress: {type(exc).__name__}"]


def _remember_agent_url() -> str:
    url = _public_url_from_agent()
    if url:
        _note_public_url(url)
    return url


def _start() -> list[str]:
    if _health_ok():
        _remember_agent_url()
        return _describe("ingress already listening")
    stale = _read_state()
    if stale:
        _kill(stale.get("ngrok_pid"))
        _kill(stale.get("receiver_pid"))
        _state_path().unlink(missing_ok=True)
    _spawn_serve()
    deadline = time.time() + 20.0
    while time.time() < deadline:
        if _health_ok():
            break
        time.sleep(0.25)
    else:
        return ["ingress: receiver did not bind 127.0.0.1:8090 (see ingress.log)"]
    deadline = time.time() + 15.0
    while time.time() < deadline:
        if _remember_agent_url() or str(_read_state().get("public_url") or ""):
            break
        if _read_state().get("ngrok") in {"down", "missing"}:
            break
        time.sleep(0.25)
    return _describe("ingress listening")


def _describe(headline: str) -> list[str]:
    state = _read_state()
    lines = [f"{headline} on http://{HOST}:{PORT}"]
    url = str(state.get("public_url") or "")
    if url:
        lines.append(f"public url {url}")
        if not reserved_domain():
            lines.append("no reserved domain; this name changes the next time ngrok starts")
    else:
        reason = str(state.get("ngrok_error") or "").strip()
        if not reason:
            reason = "NGROK_AUTHTOKEN or the ngrok program is missing"
        lines.append("public url not up; " + reason)
    return lines


def _kill(pid: object) -> None:
    try:
        number = int(pid)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return
    if number <= 0:
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/PID", str(number), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return
    try:
        os.kill(number, 15)
    except OSError:
        return


def stop() -> list[str]:
    """Stop ngrok and the receiver started by ``start``. Other host processes stay."""
    state = _read_state()
    if not state and not _health_ok():
        return ["ingress is not running"]
    _kill(state.get("ngrok_pid"))
    _kill(state.get("receiver_pid"))
    _state_path().unlink(missing_ok=True)
    return ["ingress stopped"]


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "start"
    if command == "serve":
        return serve()
    if command == "start":
        for line in start():
            print(line)
        return 0
    if command == "stop":
        for line in stop():
            print(line)
        return 0
    print("usage: ingress.py start|stop|serve", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
