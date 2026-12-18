"""The server: a webhook receiver and an ngrok tunnel in their own container."""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = ROOT / "source" / "server"
sys.path.insert(0, str(ROOT / "tools" / "scripts"))
sys.path.insert(0, str(ROOT / "source" / "contracts"))

_spec = importlib.util.spec_from_file_location("samdesk_server", SERVER_DIR / "server.py")
assert _spec is not None and _spec.loader is not None
server = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(server)

COMPOSE = (ROOT / "source" / "docker-compose.yml").read_text(encoding="utf-8")
CANVAS_DOCKERFILE = (ROOT / "source" / "docker" / "Dockerfile").read_text(encoding="utf-8")
SERVER_DOCKERFILE = (SERVER_DIR / "Dockerfile").read_text(encoding="utf-8")


def _sign(body: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return "sha256=" + digest


def _service(name: str) -> str:
    """The text of one service in the compose file."""
    start = COMPOSE.index(f"\n  {name}:\n") + 1
    # Ends at the next service, the next comment at service depth, or a top-level key.
    end = re.compile(r"^(  [a-z#]|[a-z])", re.M).search(COMPOSE, start + len(name) + 4)
    return COMPOSE[start : end.start() if end else len(COMPOSE)]


def test_health_is_the_only_open_get() -> None:
    status, body = server.route("GET", "/health", "", b"", "")
    assert status == 200
    assert b"samdesk-server" in body
    assert server.route("GET", "/github/webhook", "", b"", "secret")[0] == 404


def test_webhook_refuses_a_missing_or_bad_signature() -> None:
    body = b'{"action":"closed"}'
    assert server.route("POST", "/github/webhook", "", body, "")[0] == 503
    assert server.route("POST", "/github/webhook", "sha256=00", body, "secret")[0] == 401
    signed = _sign(body, "secret")
    assert server.signature_ok(body, signed, "secret")
    assert server.route("POST", "/github/webhook", signed, body, "secret") == (204, b"")


def test_mcp_requires_its_own_credential() -> None:
    assert server.route("POST", "/mcp", "", b"{}", "webhook-secret")[0] == 401
    assert server.route("GET", "/mcp/tools", "", b"", "webhook-secret")[0] == 401


def test_ngrok_publishes_only_the_receiver_port() -> None:
    argv = server.ngrok_argv(server.PORT)
    assert argv[:3] == ["ngrok", "http", f"127.0.0.1:{server.PORT}"]
    assert "--inspect=false" in argv
    for other in ("6379", "8080", "8082", "15900"):
        assert other not in " ".join(argv)
    reserved = server.ngrok_argv(server.PORT, "samdesk.ngrok.dev")
    assert reserved[reserved.index("--domain") + 1] == "samdesk.ngrok.dev"


def test_ngrok_gets_the_authtoken_and_nothing_else_secret(monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "must-not-pass")
    env = server.ngrok_env("tok-123")
    assert env["NGROK_AUTHTOKEN"] == "tok-123"
    assert set(env) == {"PATH", "NGROK_AUTHTOKEN"}
    assert set(server.ngrok_env("")) == {"PATH"}


def test_secrets_are_read_from_files(tmp_path) -> None:
    (tmp_path / "GITHUB_WEBHOOK_SECRET").write_text("shh\n", encoding="utf-8")
    assert server.read_secret("GITHUB_WEBHOOK_SECRET", str(tmp_path)) == "shh"
    assert server.read_secret("NGROK_AUTHTOKEN", str(tmp_path)) == ""


def test_old_agent_is_reported_as_the_failure() -> None:
    text = 'ERROR: authentication failed: agent version "3.3.1" is too old. ERR_NGROK_121'
    assert "too old" in server.ngrok_failure(text)
    assert server.ngrok_failure("started tunnel") == ""
    assert server.ngrok_failure("ERR_NGROK_108 too many sessions") == "ngrok failed (ERR_NGROK_108)"
    assert "ERR_NGROK_105" in server.ngrok_failure("ERR_NGROK_105 bad token")


def test_agent_status_supplies_the_public_url() -> None:
    payload = {
        "tunnels": [
            {"public_url": "https://dashboard.ngrok.com/signup", "proto": "https"},
            {"public_url": "https://nimble-parchment-marsupial.ngrok-free.dev", "proto": "https"},
        ]
    }
    assert server.tunnel_url_from_api(payload) == "https://nimble-parchment-marsupial.ngrok-free.dev"
    assert server.tunnel_url_from_api({}) == ""


def test_signup_links_are_not_a_tunnel() -> None:
    assert server.tunnel_url("https://dashboard.ngrok.com/signup") == ""
    assert server.tunnel_url("https://ngrok.com/tos") == ""
    assert server.tunnel_url("https://abcd.ngrok-free.app") == "https://abcd.ngrok-free.app"
    assert server.tunnel_url("https://desk.example.com", "desk.example.com") == "https://desk.example.com"


def test_only_a_pull_request_reaches_the_cable_log(tmp_path) -> None:
    from samdesk_contracts.json_cable import DeliveryWatch, packet_from_line

    body = json.dumps({"action": "opened", "number": 7, "pull_request": {"title": "t", "number": 7}}).encode()
    log = tmp_path / server.PULL_REQUESTS_NAME
    watch = DeliveryWatch()
    assert watch.take(log) == []

    server.remember_delivery("ping", "d0", b"{}", tmp_path)
    server.remember_delivery("pull_request", "d1", body, tmp_path)
    server.remember_delivery("pull_request", "", body, tmp_path)

    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    # The contract reads exactly what this server writes.
    assert packet_from_line(lines[0]) == {"event": "pull_request", "delivery": "d1", "body": json.loads(body)}
    assert [p["delivery"] for p in watch.take(log)] == ["d1"]
    events = (tmp_path / server.EVENTS_NAME).read_text(encoding="utf-8").splitlines()
    assert len(events) == 3
    assert json.loads(events[1])["number"] == 7
    assert "pull_request" not in json.loads(events[1])


def test_state_is_written_for_the_launchers(tmp_path) -> None:
    server.write_state({"port": 8090, "public_url": "https://a.ngrok-free.dev", "error": ""}, tmp_path)
    saved = json.loads((tmp_path / server.STATE_NAME).read_text(encoding="utf-8"))
    assert saved["public_url"] == "https://a.ngrok-free.dev"


def test_compose_server_is_its_own_service_with_nothing_published() -> None:
    block = _service("server")
    assert "container_name: samdesk-server" in block
    assert "ports:" not in block
    assert "0.0.0.0" not in block
    # Not read_only: compose writes env-sourced secrets into /run/secrets.
    assert "no-new-privileges:true" in block
    assert "../output/ingress:/data" in block
    assert "./server/server.py:/app/server.py:ro" in block
    assert "docker.sock" not in block


def test_only_the_server_gets_the_tunnel_secrets() -> None:
    server_block = _service("server")
    canvas_block = _service("canvas")
    for name in ("GITHUB_WEBHOOK_SECRET", "NGROK_AUTHTOKEN"):
        assert f"      - {name}\n" in server_block.replace("\r\n", "\n")
        assert name not in canvas_block
    for name in ("CURSOR_API_KEY", "GH_TOKEN", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "AGENT_GH_TOKEN"):
        assert name not in server_block


def test_server_image_pins_ngrok_and_the_canvas_image_has_none() -> None:
    assert "FROM ngrok/ngrok:3" in SERVER_DOCKERFILE
    assert "COPY --from=ngrok" in SERVER_DOCKERFILE
    assert "web_addr: 127.0.0.1:4040" in (SERVER_DIR / "ngrok.yml").read_text(encoding="utf-8")
    assert "ngrok" not in CANVAS_DOCKERFILE.lower()
    assert "8090" not in COMPOSE.split("\n  server:\n")[0]


def test_launchers_report_the_address_from_the_state_file(tmp_path, monkeypatch) -> None:
    import ingress_status

    state = tmp_path / "state.json"
    monkeypatch.setattr(ingress_status, "STATE_FILE", state)
    monkeypatch.setattr(ingress_status, "reserved_domain", lambda: "")

    state.write_text(json.dumps({"public_url": "https://a.ngrok-free.dev"}), encoding="utf-8")
    lines = ingress_status.report(wait=1)
    assert lines[0] == "server up; public url https://a.ngrok-free.dev"
    assert "no reserved domain" in lines[1]

    ingress_status.reset()
    assert not state.exists()
    assert "has not answered" in ingress_status.report(wait=0)[0]

    state.write_text(json.dumps({"public_url": "", "error": "NGROK_AUTHTOKEN is not set"}), encoding="utf-8")
    assert ingress_status.report(wait=0) == ["public url not up; NGROK_AUTHTOKEN is not set"]


def test_compose_env_hands_the_reserved_name_and_the_compose_secrets(tmp_path, monkeypatch) -> None:
    import stack_env
    from samdesk_contracts.secret_store import LaunchSecrets

    monkeypatch.setenv("SAMDESK_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("NGROK_DOMAIN", "from-the-shell.ngrok.dev")
    asked: list[tuple[str, ...]] = []

    def fake(names):
        asked.append(tuple(names))
        values = {name: f"v-{name}" for name in names}
        return LaunchSecrets(values=values, sources={n: "1Password" for n in names})

    monkeypatch.setattr(stack_env, "resolve_launch_secrets", fake)
    env, _notes = stack_env.compose_env()
    assert asked == [
        (
            "CURSOR_API_KEY",
            "GH_TOKEN",
            "ANTHROPIC_API_KEY",
            "CLAUDE_CODE_OAUTH_TOKEN",
            "AGENT_GH_TOKEN",
            "GITHUB_WEBHOOK_SECRET",
            "NGROK_AUTHTOKEN",
        )
    ]
    assert env["NGROK_AUTHTOKEN"] == "v-NGROK_AUTHTOKEN"
    assert env["GITHUB_WEBHOOK_SECRET"] == "v-GITHUB_WEBHOOK_SECRET"
    assert env["NGROK_DOMAIN"] == ""

    (tmp_path / "ngrok.json").write_text(json.dumps({"domain": "bar.ngrok.dev"}), encoding="utf-8")
    assert stack_env.compose_env()[0]["NGROK_DOMAIN"] == "bar.ngrok.dev"
