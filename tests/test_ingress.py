"""Host ingress: one loopback receiver, and an ngrok command that publishes only that port."""

from __future__ import annotations

import hashlib
import hmac
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "scripts"))

from ingress import (  # noqa: E402
    HOST,
    PORT,
    ngrok_argv,
    route,
    signature_ok,
    tunnel_url,
)

DOCKERFILE = (ROOT / "source" / "docker" / "Dockerfile").read_text(encoding="utf-8")
COMPOSE = (ROOT / "source" / "docker-compose.yml").read_text(encoding="utf-8")


def _sign(body: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return "sha256=" + digest


def test_health_is_the_only_open_get() -> None:
    status, body = route("GET", "/health", "", b"", "")
    assert status == 200
    assert b"samdesk-ingress" in body
    assert route("GET", "/github/webhook", "", b"", "secret")[0] == 404


def test_webhook_refuses_a_missing_or_bad_signature() -> None:
    body = b'{"action":"closed"}'
    assert route("POST", "/github/webhook", "", body, "")[0] == 503
    assert route("POST", "/github/webhook", "sha256=00", body, "secret")[0] == 401
    signed = _sign(body, "secret")
    assert signature_ok(body, signed, "secret")
    assert route("POST", "/github/webhook", signed, body, "secret") == (204, b"")


def test_mcp_requires_its_own_credential() -> None:
    assert route("POST", "/mcp", "", b"{}", "webhook-secret")[0] == 401
    assert route("GET", "/mcp/tools", "", b"", "webhook-secret")[0] == 401


def test_ngrok_publishes_only_the_ingress_port() -> None:
    argv = ngrok_argv("ngrok", PORT, "")
    assert f"{HOST}:{PORT}" in argv
    assert "--inspect=false" in argv
    assert "6379" not in argv
    assert "8082" not in argv
    assert "15900" not in argv
    reserved = ngrok_argv("ngrok", PORT, "samdesk.ngrok.dev")
    assert reserved[reserved.index("--domain") + 1] == "samdesk.ngrok.dev"


def test_old_agent_is_reported_as_the_failure() -> None:
    from ingress import ngrok_failure

    text = 'ERROR: authentication failed: agent version "3.3.1" is too old. ERR_NGROK_121'
    assert ngrok_failure(text) == "ngrok agent is too old; run ngrok update"
    assert ngrok_failure("started tunnel") == ""


def test_agent_status_supplies_the_public_url() -> None:
    from ingress import tunnel_url_from_api

    payload = {
        "tunnels": [
            {"public_url": "https://dashboard.ngrok.com/signup", "proto": "https"},
            {"public_url": "https://nimble-parchment-marsupial.ngrok-free.dev", "proto": "https"},
        ]
    }
    assert tunnel_url_from_api(payload) == "https://nimble-parchment-marsupial.ngrok-free.dev"


def test_signup_links_are_not_a_tunnel() -> None:
    assert tunnel_url("https://dashboard.ngrok.com/signup") == ""
    assert tunnel_url("https://ngrok.com/tos") == ""
    assert tunnel_url("https://abcd.ngrok-free.app") == "https://abcd.ngrok-free.app"
    assert tunnel_url("https://desk.example.com", "desk.example.com") == "https://desk.example.com"


def test_canvas_image_does_not_install_ngrok() -> None:
    assert "ngrok" not in DOCKERFILE.lower()
    assert "8090" not in COMPOSE
    assert "127.0.0.1:8082:8080" in COMPOSE
    assert "127.0.0.1:6379:6379" in COMPOSE
