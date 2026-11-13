"""server.py under hostile input: Content-Length, signature header, ngrok output.

The receiver sits behind a public tunnel, so every header is attacker data.
"""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import socket
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "samdesk_server_hardening", ROOT / "source" / "server" / "server.py"
)
assert _spec is not None and _spec.loader is not None
server = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(server)

SECRET = "hook-secret"


def _sign(body: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


@pytest.fixture
def live(tmp_path, monkeypatch):
    """The real handler on an ephemeral loopback port, with a short timeout."""
    monkeypatch.setattr(server, "DATA_DIR", tmp_path)
    monkeypatch.setattr(server._Handler, "webhook_secret", SECRET)
    monkeypatch.setattr(server._Handler, "timeout", 0.5)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server._Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd.server_address[1], tmp_path
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def _raw(port: int, request: bytes, *, read_timeout: float = 5.0) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=read_timeout) as sock:
        sock.sendall(request)
        chunks = []
        while True:
            try:
                data = sock.recv(4096)
            except OSError:
                break
            if not data:
                break
            chunks.append(data)
    return b"".join(chunks)


def _status(response: bytes) -> int:
    assert response.startswith(b"HTTP/"), response
    return int(response.split(b" ", 2)[1])


def _post(port: int, headers: dict[str, str], body: bytes = b"") -> bytes:
    head = "POST /github/webhook HTTP/1.0\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items())
    return _raw(port, head.encode("latin-1") + b"\r\n" + body)


# --- Content-Length -----------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["", "   ", "0", "17", " 5 ", str(server.MAX_BODY)],
)
def test_a_plain_count_is_accepted(value) -> None:
    assert server.content_length(value) == (int(value) if value.strip() else 0)


def test_a_missing_header_is_an_empty_body() -> None:
    assert server.content_length(None) == 0


@pytest.mark.parametrize(
    "value",
    ["-1", "-0", "+5", "abc", "1.5", "1e3", "0x10", "1 2", "\u0663", "\u00b2", "5;6"],
)
def test_anything_but_ascii_digits_is_refused(value) -> None:
    assert server.content_length(value) is None


def test_an_over_cap_or_absurd_count_is_over_the_cap() -> None:
    assert server.content_length(str(server.MAX_BODY + 1)) > server.MAX_BODY
    # Past the interpreter's int-from-string digit limit: still an answer, not a ValueError.
    assert server.content_length("9" * 5000) > server.MAX_BODY


@pytest.mark.parametrize("value", ["-1", "abc", "0x10", "1.5"])
def test_a_bad_content_length_is_a_400_not_a_hang_or_a_crash(live, value) -> None:
    port, _ = live
    response = _post(port, {"Content-Length": value, "X-Hub-Signature-256": "sha256=00"})
    assert _status(response) == 400


def test_an_over_cap_content_length_is_a_413_without_reading(live) -> None:
    port, _ = live
    response = _post(port, {"Content-Length": str(server.MAX_BODY + 1)})
    assert _status(response) == 413


def test_a_client_that_promises_a_body_and_stalls_is_dropped(live) -> None:
    port, _ = live
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(b"POST /github/webhook HTTP/1.0\r\nContent-Length: 100\r\n\r\nabc")
        data = sock.recv(4096)  # the server's own timeout answers; we send nothing more
    assert _status(data) == 408


def test_a_client_that_never_finishes_its_headers_frees_the_thread(live) -> None:
    port, _ = live
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(b"POST /github/webhook HTTP/1.0\r\nContent-Le")
        assert sock.recv(4096) == b""  # closed by the handler timeout


def test_the_handler_has_a_socket_timeout() -> None:
    assert server._Handler.timeout and server._Handler.timeout > 0


def test_a_signed_delivery_still_lands(live) -> None:
    port, folder = live
    body = json.dumps({"action": "opened", "number": 3, "pull_request": {"number": 3}}).encode()
    response = _post(
        port,
        {
            "Content-Length": str(len(body)),
            "X-Hub-Signature-256": _sign(body),
            "X-GitHub-Event": "pull_request",
            "X-GitHub-Delivery": "d-1",
        },
        body,
    )
    assert _status(response) == 204
    line = (folder / server.PULL_REQUESTS_NAME).read_text(encoding="utf-8").splitlines()[0]
    assert json.loads(line)["delivery"] == "d-1"


# --- signature header ---------------------------------------------------------


def test_a_non_ascii_signature_is_false_not_a_type_error() -> None:
    body = b"{}"
    good = _sign(body)
    # Same character count as a real header, but not ASCII.
    hostile = "sha256=" + "\u00e9" * 64
    assert len(hostile) == len(good)
    assert server.signature_ok(body, hostile, SECRET) is False
    assert server.route("POST", "/github/webhook", hostile, body, SECRET)[0] == 401
    assert server.signature_ok(body, "sha256=\ud800", SECRET) is False
    assert server.signature_ok(body, good, SECRET) is True


def test_a_non_ascii_signature_header_over_the_wire_is_a_401(live) -> None:
    port, _ = live
    body = b"{}"
    request = (
        b"POST /github/webhook HTTP/1.0\r\nContent-Length: 2\r\nX-Hub-Signature-256: sha256="
        + "\u00e9".encode("latin-1") * 64
        + b"\r\n\r\n"
        + body
    )
    assert _status(_raw(port, request)) == 401


# --- ngrok output -------------------------------------------------------------

BAD_TOKEN_105 = (
    '{"lvl":"eror","msg":"failed to auth","err":"authentication failed: The authtoken you '
    'specified does not look like a proper ngrok authtoken.\\r\\n\\r\\nERR_NGROK_105\\r\\n"}'
)
BAD_TOKEN_107 = (
    '{"lvl":"eror","msg":"failed to auth","err":"authentication failed: The authtoken you '
    'specified is properly formed, but it is invalid.\\r\\n\\r\\nERR_NGROK_107\\r\\n"}'
)


def test_an_invalid_token_error_surfaces_with_its_code() -> None:
    assert server.ngrok_failure(BAD_TOKEN_105) == (
        "ngrok rejected NGROK_AUTHTOKEN (ERR_NGROK_105); check the token"
    )
    assert "ERR_NGROK_107" in server.ngrok_failure(BAD_TOKEN_107)


def test_ngrok_spells_error_eror_and_both_levels_count() -> None:
    assert server.ngrok_failure('{"lvl":"eror","msg":"session closed"}') == (
        "ngrok failed to open a tunnel"
    )
    assert server.ngrok_failure('{"lvl":"crit","msg":"x"}') == "ngrok failed to open a tunnel"
    assert server.ngrok_failure('{"lvl":"error","msg":"x"}') == "ngrok failed to open a tunnel"
    assert server.ngrok_failure('{"lvl":"info","msg":"started tunnel"}') == ""
    assert server.ngrok_failure('{"lvl":"warn","msg":"retrying"}') == ""


def test_a_code_inside_json_escapes_is_still_found() -> None:
    line = '{"lvl":"eror","err":"\\r\\nERR_NGROK_108\\r\\n"}'
    assert server.ngrok_failure(line) == "ngrok failed (ERR_NGROK_108)"


def test_the_message_never_repeats_the_line() -> None:
    line = '{"lvl":"eror","msg":"https://evil.example/leak?t=SECRETVALUE"}'
    assert "SECRETVALUE" not in server.ngrok_failure(line)


def test_the_token_value_is_redacted_and_the_line_is_kept() -> None:
    token = "2abcDEF_ghiJKL0123456789"
    line = f'{{"lvl":"eror","err":"bad authtoken {token}\\r\\nERR_NGROK_107"}}'
    safe = server.redact_token(line, token)
    assert token not in safe
    assert server.REDACTED_TOKEN in safe
    assert "ERR_NGROK_107" in safe
    assert "ERR_NGROK_107" in server.ngrok_failure(safe)
    assert server.redact_token("plain", "") == "plain"


def test_run_ngrok_reports_a_bad_token_and_keeps_it_out_of_state_and_console(
    monkeypatch, capsys
) -> None:
    token = "2abcDEF_ghiJKL0123456789"
    line = BAD_TOKEN_107.replace("is invalid", f"is invalid ({token})") + "\n"
    states: list[dict] = []
    monkeypatch.setattr(server, "update_state", lambda **kw: states.append(kw))

    class Process:
        stdout = iter([line])

        def wait(self):
            raise KeyboardInterrupt  # leave the retry loop after one pass

    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **k: Process())
    with pytest.raises(KeyboardInterrupt):
        server.run_ngrok(token, "")

    errors = [s["error"] for s in states if s.get("error")]
    assert errors == ["ngrok rejected NGROK_AUTHTOKEN (ERR_NGROK_107); check the token"]
    out = capsys.readouterr().out
    assert token not in out
    assert token not in json.dumps(states)
