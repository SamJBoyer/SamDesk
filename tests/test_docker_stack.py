"""Static checks for the operator Docker stack (no daemon required)."""

from __future__ import annotations

import json
import re
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "source"
TOOLS = ROOT / "tools"
COMPOSE = (SOURCE / "docker-compose.yml").read_text(encoding="utf-8")
DOCKERFILE = (SOURCE / "docker" / "Dockerfile").read_text(encoding="utf-8")
ENTRYPOINT = (SOURCE / "docker" / "entrypoint.py").read_text(encoding="utf-8")
CANVAS_MAIN = (SOURCE / "canvas" / "samdesk_canvas" / "main.py").read_text(encoding="utf-8")
ENGINE = (SOURCE / "engine" / "samdesk_engine" / "engine.py").read_text(encoding="utf-8")
UP = (TOOLS / "scripts" / "up.py").read_text(encoding="utf-8")
DOWN = (TOOLS / "scripts" / "down.py").read_text(encoding="utf-8")
LAUNCH = (TOOLS / "scripts" / "launch.py").read_text(encoding="utf-8")
STACK_ENV = (TOOLS / "scripts" / "stack_env.py").read_text(encoding="utf-8")
INSTALL_ICON = (TOOLS / "scripts" / "install_desktop_icon.py").read_text(encoding="utf-8")
DOCKERIGNORE = (SOURCE / ".dockerignore").read_text(encoding="utf-8")


def _scripts_on_path() -> None:
    scripts = str(TOOLS / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)


def test_compose_runs_canvas_with_its_own_redis() -> None:
    assert "container_name: samdesk-canvas" in COMPOSE
    assert "container_name: samdesk-redis\n" not in COMPOSE
    assert "image: redis:" not in COMPOSE
    assert "REDIS_URL: redis://127.0.0.1:6379/0" in COMPOSE
    assert "127.0.0.1:6379:6379" in COMPOSE
    assert "127.0.0.1:8082:8080" in COMPOSE
    assert "127.0.0.1:15900:15900/udp" in COMPOSE
    assert "127.0.0.1:15900:15900/tcp" in COMPOSE
    assert "SELKIES_WEBRTC_UDP_MUX_PORT: \"15900\"" in COMPOSE
    assert "dockerfile: docker/Dockerfile" in COMPOSE
    assert "DEV_FLUSH_MODE: ${DEV_FLUSH_MODE:-0}" in COMPOSE


def test_compose_does_not_publish_on_all_interfaces() -> None:
    assert '"6379:6379"' not in COMPOSE
    assert '"8082:8080"' not in COMPOSE
    assert '"6080:6080"' not in COMPOSE
    assert '"5540:5540"' not in COMPOSE
    assert '"8765:8765"' not in COMPOSE
    # The one 0.0.0.0 is the MCP server's in-container bind, which the
    # loopback-only publish 127.0.0.1:8765:8765 is the only way to reach.
    assert COMPOSE.replace('SAMDESK_MCP_BIND: "0.0.0.0"', "").count("0.0.0.0") == 0
    assert "127.0.0.1:8765:8765" in COMPOSE


def test_compose_publishes_redis_insight_on_loopback() -> None:
    assert "container_name: samdesk-redis-insight" in COMPOSE
    assert "image: redis/redisinsight:3.8.0" in COMPOSE
    assert "127.0.0.1:5540:5540" in COMPOSE
    assert "RI_REDIS_HOST: canvas" in COMPOSE
    assert 'RI_REDIS_PORT: "6379"' in COMPOSE
    assert "RI_REDIS_ALIAS: samdesk" in COMPOSE
    assert "redis-insight:/data" in COMPOSE


def test_requirements_change_does_not_rebuild_selkies() -> None:
    selkies_venv = DOCKERFILE.index("\n    python3 -m venv /opt/selkies-venv")
    requirements = DOCKERFILE.index("\nCOPY requirements.txt")
    assert selkies_venv < requirements
    assert "build-essential" not in DOCKERFILE
    assert "--mount=type=cache,id=samdesk-pip" in DOCKERFILE
    assert "rm -rf /src/.git" in DOCKERFILE


def test_canvas_image_uses_samdesk_and_selkies() -> None:
    assert "python3.13" in DOCKERFILE
    assert "/opt/samdesk" in DOCKERFILE
    assert "requirements.txt" in DOCKERFILE
    assert "pip install -e" not in DOCKERFILE
    assert "/opt/conda" not in DOCKERFILE
    assert "miniforge" not in DOCKERFILE.lower()
    assert "selkies" in DOCKERFILE
    assert "pixelflux" in DOCKERFILE
    assert "/opt/selkies-venv" in DOCKERFILE
    assert "xvfb" in DOCKERFILE
    assert "redis-server" in DOCKERFILE
    assert "tini" in DOCKERFILE
    assert "novnc" not in DOCKERFILE.lower()
    assert "x11vnc" not in DOCKERFILE
    assert "websockify" not in DOCKERFILE
    assert "openbox" not in DOCKERFILE
    assert "docker.sock" not in DOCKERFILE
    assert "privileged" not in DOCKERFILE.lower()
    assert "selkies_pixelflux_compat.py" in DOCKERFILE
    assert "selkies_pixelflux_compat.pth" in DOCKERFILE
    assert "SELKIES_REF=" in DOCKERFILE
    assert "pixelflux/releases/download/fb6c91f/" in DOCKERFILE
    assert "EXPOSE 8080 15900" in DOCKERFILE
    assert "SELKIES_WEBRTC_UDP_MUX_PORT=15900" in DOCKERFILE


def test_compose_bind_mounts_the_worktree() -> None:
    assert "..:/workspace" in COMPOSE


def test_selkies_pixelflux_compat_shim_aliases_software_encoders() -> None:
    shim = (SOURCE / "docker" / "selkies_pixelflux_compat.py").read_text(encoding="utf-8")
    hook = (SOURCE / "docker" / "selkies_pixelflux_compat.pth").read_text(encoding="utf-8")
    assert "SOFTWARE_ENCODERS" in shim
    assert "SOFTWARE_H264_ENCODER" in shim
    assert "import selkies_pixelflux_compat" in hook


def test_boot_splash_is_painted_before_the_canvas_starts() -> None:
    assert "COPY docker/splash.py /usr/local/bin/samdesk_splash.py" in DOCKERFILE
    main = ENTRYPOINT.split("def main()", 1)[1]
    assert main.index("start_xvfb()") < main.index("show_boot_splash()")
    assert main.index("show_boot_splash()") < main.index("start_canvas()")


def test_entrypoint_starts_display_then_canvas_then_selkies() -> None:
    assert "Xvfb" in ENTRYPOINT
    assert "selkies" in ENTRYPOINT
    assert '"-m", "samdesk_canvas"' in ENTRYPOINT
    assert "SAMDESK_FILL_DISPLAY" in ENTRYPOINT
    assert "SAMDESK_VIEWPORT_DECORATED" in ENTRYPOINT
    assert "start_redis" in ENTRYPOINT
    assert "redis-server" in ENTRYPOINT
    assert "redis://127.0.0.1:6379/0" in ENTRYPOINT
    assert "wait_for_redis" not in ENTRYPOINT
    assert "x11vnc" not in ENTRYPOINT
    assert "websockify" not in ENTRYPOINT
    assert "openbox" not in ENTRYPOINT


def test_selkies_webrtc_is_loopback_advertised() -> None:
    assert "SELKIES_WEBRTC_PUBLIC_IP: \"127.0.0.1\"" in COMPOSE
    assert "SELKIES_ENABLE_RESIZE: \"true\"" in COMPOSE
    assert "--webrtc-ice-lite" in ENTRYPOINT
    assert "SELKIES_ENCODER" in ENTRYPOINT
    assert 'or "h264enc"' in ENTRYPOINT


def test_undecorated_viewport_fills_xvfb() -> None:
    """The SamDesk Engine owns the viewport; samdesk_canvas.main only composes panels."""
    assert '{"x_pos": 0, "y_pos": 0}' in ENGINE
    assert "fill_display" in ENGINE
    assert "maximize_viewport" not in ENGINE
    assert "maximize_viewport" not in CANVAS_MAIN


def test_supervisor_only_connects_to_redis() -> None:
    package = SOURCE / "engine" / "samdesk_engine" / "supervisor"
    bus = (package / "redis_bus.py").read_text(encoding="utf-8")
    main = (package / "service.py").read_text(encoding="utf-8")
    assert not (package / "redis_provision.py").exists()
    assert not (SOURCE / "supervisor").exists()
    assert not (TOOLS / "scripts" / "start_redis.py").exists()
    assert not (TOOLS / "scripts" / "stop_redis.py").exists()
    assert "docker" not in bus.lower()
    assert "provision_redis" not in bus
    assert "connect_handles" in main
    assert "provision_redis" not in main


def test_stack_helpers_target_compose() -> None:
    assert "docker-compose.yml" in STACK_ENV
    assert "compose_files()" in UP
    assert "compose_env()" in UP
    assert '"up", "--build", "-d"' in UP
    assert "docker-compose.yml" in DOWN
    assert '"down"' in DOWN
    assert "taskkill" not in DOWN


def test_canvas_gets_secrets_as_files_not_variables() -> None:
    assert "SAMDESK_SECRETS_DIR: /run/secrets" in COMPOSE
    # A bind onto /workspace/.env makes Docker create the host file when it
    # is missing. The security model does not use a .env, so nothing mounts one.
    assert "env.masked" not in COMPOSE
    assert "/workspace/.env" not in COMPOSE
    assert not (SOURCE / "docker" / "env.masked").exists()
    for name in ("CURSOR_API_KEY", "GH_TOKEN", "GITHUB_TOKEN"):
        assert f"{name}: ${{" not in COMPOSE


def test_compose_delivers_every_secret_a_node_declares() -> None:
    _scripts_on_path()
    from stack_env import AGENT_HOST_SECRETS, CANVAS_SECRETS, COMPOSE_SECRETS, SERVER_SECRETS

    from samdesk_contracts.secrets import SECRET_ALIASES, declared_secret_names

    top = COMPOSE[COMPOSE.index("\nsecrets:\n") :]
    declared = re.findall(r"^  ([A-Z][A-Z0-9_]*):\n    environment: \1$", top, re.M)
    assert tuple(declared) == COMPOSE_SECRETS

    def listed(service_name: str) -> tuple[str, ...]:
        start = COMPOSE.index(f"\n  {service_name}:\n")
        block = COMPOSE[COMPOSE.index("\n    secrets:\n", start) :].split("\n    volumes:")[0]
        return tuple(re.findall(r"^      - ([A-Z][A-Z0-9_]*)$", block, re.M))

    # Each service lists only its own secrets; the canvas never sees the server's.
    assert listed("canvas") == CANVAS_SECRETS
    assert listed("server") == SERVER_SECRETS
    assert listed("agent-host") == AGENT_HOST_SECRETS

    aliases = {alias for names in SECRET_ALIASES.values() for alias in names}
    assert declared_secret_names() - aliases <= set(COMPOSE_SECRETS)


def test_images_never_copy_secrets() -> None:
    lines = DOCKERIGNORE.splitlines()
    assert ".env" in lines


def test_folder_grants_become_an_override_outside_the_repo(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SAMDESK_CONFIG_DIR", str(tmp_path / "config"))
    _scripts_on_path()
    import stack_env

    from samdesk_contracts.secret_store import grant_folder

    assert stack_env.compose_files() == ["-f", str(stack_env.COMPOSE_FILE)]
    assert not stack_env.override_path().exists()

    notes = tmp_path / "Notes"
    notes.mkdir()
    grant_folder("notes", notes)
    files = stack_env.compose_files()
    override = stack_env.override_path()
    assert files == ["-f", str(stack_env.COMPOSE_FILE), "-f", str(override)]
    assert ROOT not in override.parents
    canvas = json.loads(override.read_text(encoding="utf-8"))["services"]["canvas"]
    assert canvas["volumes"] == [
        {
            "type": "bind",
            "source": notes.resolve().as_posix(),
            "target": "/resources/notes",
            "read_only": True,
        }
    ]
    assert json.loads(canvas["environment"]["SAMDESK_FOLDERS"]) == {
        "notes": {"path": "/resources/notes", "writable": False}
    }


def test_launch_opens_selkies_without_forcing_rebuild() -> None:
    assert "compose_files()" in LAUNCH
    assert "compose_env()" in LAUNCH
    assert "http://127.0.0.1:8082" in LAUNCH
    assert "webbrowser.open" in LAUNCH
    assert '["up", "-d"]' in LAUNCH
    assert "Docker Desktop" in LAUNCH
    assert "taskkill" not in LAUNCH
    assert "install_desktop_icon.py" in INSTALL_ICON
    assert "launch.py" in INSTALL_ICON
    assert "WScript.Shell" in INSTALL_ICON
    assert "SamDesk.lnk" in INSTALL_ICON


def test_install_icon_writes_valid_ico(tmp_path: Path) -> None:
    _scripts_on_path()
    import install_desktop_icon  # noqa: E402

    ico = tmp_path / "samdesk.ico"
    install_desktop_icon.write_ico(ico, size=32)
    data = ico.read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", data)
    assert reserved == 0
    assert kind == 1
    assert count == 1
    assert data[6] == 32
    assert data[7] == 32


def _compose_service_networks(name: str) -> list[str]:
    start = COMPOSE.index(f"\n  {name}:\n") + 1
    nxt = re.compile(r"^(  [a-z#]|[a-z])", re.M).search(COMPOSE, start + len(name) + 4)
    block = COMPOSE[start : nxt.start() if nxt else len(COMPOSE)].replace("\r\n", "\n")
    found = re.search(r"^    networks:\n((?:      - [a-z_-]+\n)+)", block, re.M)
    assert found, f"{name} must name its networks"
    return re.findall(r"- ([a-z_-]+)", found.group(1))


def test_the_internet_facing_server_cannot_reach_the_redis_bus() -> None:
    """Redis in canvas has no password and binds 0.0.0.0, so the network is the wall.

    Anything on the bus network can XADD SUPERVISOR:LAUNCHREQUEST. The server
    (public, behind ngrok) must not share a network with canvas or Redis Insight.
    """
    canvas = _compose_service_networks("canvas")
    insight = _compose_service_networks("redis-insight")
    server = _compose_service_networks("server")
    assert canvas == insight == ["bus"]
    assert server == ["ingress"]
    assert not set(server) & (set(canvas) | set(insight))
    top = COMPOSE[COMPOSE.index("\nnetworks:\n") :].replace("\r\n", "\n")
    assert re.search(r"^  bus:", top, re.M)
    assert re.search(r"^  ingress:", top, re.M)
    assert "default" not in top.split("\nvolumes:")[0]


def test_the_server_service_never_talks_to_redis_or_the_canvas() -> None:
    # The compose split above relies on this: server.py needs only its data
    # folder and the internet, so it can live on a network with no bus on it.
    source = (SOURCE / "server" / "server.py").read_text(encoding="utf-8")
    code = source.split('"""', 2)[2]  # past the module docstring
    for needle in ("redis", "6379", "canvas", "samdesk_contracts"):
        assert needle not in code.lower(), needle


def _service(name: str) -> str:
    """The text of one compose service (up to the next top-level or service key)."""
    start = COMPOSE.index(f"\n  {name}:\n") + 1
    rest = COMPOSE[start:]
    end = re.search(r"\n(?:  [a-z][a-z-]*:|[a-z]+:)", rest[len(name) + 3 :])
    block = rest[: len(name) + 3 + end.start()] if end else rest
    # Comments (including the next service's header comment) are not configuration.
    return chr(10).join(line for line in block.splitlines() if not line.lstrip().startswith("#")) + chr(10)


def _list(block: str, key: str) -> list[str]:
    match = re.search(rf"^    {key}:\n((?:      - .*\n)+)", block + "\n", re.M)
    return re.findall(r"^      - (.+)$", match.group(1), re.M) if match else []


def test_agent_host_shares_no_network_with_the_canvas_or_the_server() -> None:
    """The agent has a full shell; it must have no network path to SamDesk (#569)."""
    agent = _service("agent-host")
    networks = _list(agent, "networks")
    assert networks == ["agent-net"]
    for other in ("canvas", "server", "redis-insight"):
        assert not set(networks) & set(_list(_service(other), "networks")), other
    assert "network_mode" not in agent
    # Nothing is published, and nothing is added that reaches the host.
    assert "ports:" not in agent and "extra_hosts" not in agent
    assert "\n  agent-net:\n" in COMPOSE


def test_agent_host_holds_only_its_two_secrets_and_no_canvas_state() -> None:
    agent = _service("agent-host")
    assert _list(agent, "secrets") == ["CLAUDE_CODE_OAUTH_TOKEN", "AGENT_GH_TOKEN"]
    # The agent has a GitHub token of its own, not the canvas's.
    assert "      - GH_TOKEN\n" not in agent
    for other in ("canvas", "server"):
        assert "AGENT_GH_TOKEN" not in _service(other)
    for name in ("ANTHROPIC_API_KEY", "CURSOR_API_KEY", "GITHUB_WEBHOOK_SECRET", "NGROK_AUTHTOKEN"):
        assert name not in agent
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in _service("canvas")
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in _service("server")
    # No bind mount of the checkout, no SamDesk code, no Redis, no secrets directory.
    volumes = _list(agent, "volumes")
    assert volumes == ["agent-work:/agent-work", "agent-control:/agent-control"]
    assert "REDIS_URL" not in agent and "SAMDESK" not in agent


def test_agent_host_has_no_ipv6_and_a_private_tmp() -> None:
    assert "agent-net:\n    enable_ipv6: false" in COMPOSE
    agent = _service("agent-host")
    assert _list(agent, "tmpfs") == ["/tmp:mode=1777,size=2g,exec", "/var/tmp:mode=1777,size=512m,exec"]


def test_the_workspaces_are_mounted_in_agent_host_and_not_in_the_canvas() -> None:
    canvas = _service("canvas")
    assert "agent-work" not in canvas and "/agent-work" not in canvas
    assert "agent-control:/agent-control" in canvas
    assert "agent-work:/agent-work" in _service("agent-host")
    for name in ("server", "redis-insight"):
        assert "agent-" not in _service(name)


def test_agent_host_runs_with_the_capabilities_the_runner_needs_and_no_more() -> None:
    agent = _service("agent-host")
    assert _list(agent, "cap_drop") == ["ALL"]
    assert sorted(_list(agent, "cap_add")) == sorted(
        ["CHOWN", "DAC_OVERRIDE", "FOWNER", "KILL", "SETGID", "SETUID", "NET_ADMIN"]
    )
    assert "no-new-privileges:true" in agent and "privileged" not in agent
    assert "init: true" in agent and "pids_limit:" in agent


def test_the_canvas_image_no_longer_carries_the_agent() -> None:
    for needle in ("claude-code", "useradd", "AGENT_WORKDIR", "/opt/claude"):
        assert needle not in DOCKERFILE, needle
    agent_image = (SOURCE / "agent_host" / "Dockerfile").read_text(encoding="utf-8")
    code = chr(10).join(line for line in agent_image.splitlines() if not line.lstrip().startswith("#"))
    assert "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" in agent_image
    assert "seq 1 4" in agent_image or "for n in 1 2 3 4" in agent_image
    for forbidden in ("redis", "samdesk_contracts", "selkies", "ANTHROPIC_API_KEY"):
        assert forbidden not in code.lower().replace("samdesk-", ""), forbidden
