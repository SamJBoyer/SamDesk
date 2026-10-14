"""Static checks for the operator Docker stack (no daemon required)."""

from __future__ import annotations

import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
DOCKERFILE = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
ENTRYPOINT = (ROOT / "docker" / "entrypoint.py").read_text(encoding="utf-8")
CANVAS_MAIN = (ROOT / "SamDesk-Canvas" / "main.py").read_text(encoding="utf-8")
ENGINE = (ROOT / "SamDesk-Engine" / "samdesk_engine" / "engine.py").read_text(
    encoding="utf-8"
)
START_REDIS = (ROOT / "scripts" / "start_redis.py").read_text(encoding="utf-8")
STOP_REDIS = (ROOT / "scripts" / "stop_redis.py").read_text(encoding="utf-8")
UP = (ROOT / "scripts" / "up.py").read_text(encoding="utf-8")
DOWN = (ROOT / "scripts" / "down.py").read_text(encoding="utf-8")
LAUNCH = (ROOT / "scripts" / "launch.py").read_text(encoding="utf-8")
INSTALL_ICON = (ROOT / "scripts" / "install_desktop_icon.py").read_text(encoding="utf-8")


def test_compose_runs_canvas_and_redis() -> None:
    assert "container_name: samdesk-redis" in COMPOSE
    assert "container_name: samdesk-canvas" in COMPOSE
    assert "REDIS_URL: redis://redis:6379/0" in COMPOSE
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
    assert "0.0.0.0" not in COMPOSE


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
    assert ".:/workspace" in COMPOSE


def test_selkies_pixelflux_compat_shim_aliases_software_encoders() -> None:
    shim = (ROOT / "docker" / "selkies_pixelflux_compat.py").read_text(encoding="utf-8")
    hook = (ROOT / "docker" / "selkies_pixelflux_compat.pth").read_text(encoding="utf-8")
    assert "SOFTWARE_ENCODERS" in shim
    assert "SOFTWARE_H264_ENCODER" in shim
    assert "import selkies_pixelflux_compat" in hook


def test_entrypoint_starts_display_then_canvas_then_selkies() -> None:
    assert "Xvfb" in ENTRYPOINT
    assert "selkies" in ENTRYPOINT
    assert "main.py" in ENTRYPOINT
    assert "SAMDESK_FILL_DISPLAY" in ENTRYPOINT
    assert "SAMDESK_VIEWPORT_DECORATED" in ENTRYPOINT
    assert "wait_for_redis" in ENTRYPOINT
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
    """The SamDesk Engine owns the viewport; main.py only composes panels."""
    assert '{"x_pos": 0, "y_pos": 0}' in ENGINE
    assert "fill_display" in ENGINE
    assert "maximize_viewport" not in ENGINE
    assert "maximize_viewport" not in CANVAS_MAIN


def test_redis_scripts_target_compose_redis_only() -> None:
    assert "docker-compose.yml" in START_REDIS
    assert '"up", "-d", "redis"' in START_REDIS
    assert "docker-compose.redis.yml" not in START_REDIS
    assert "docker-compose.yml" in STOP_REDIS
    assert '"rm", "-sf", "redis"' in STOP_REDIS
    assert '["docker", "compose", "-f", str(COMPOSE_FILE), "down"]' not in STOP_REDIS


def test_start_redis_imports_canvas_supervisor_on_ipv4_loopback() -> None:
    """supervisor is not installed; the script must put its folder on sys.path.

    The default URL is DEFAULT_REDIS_URL (127.0.0.1). localhost on Windows
    resolves to ::1 first, and Docker Redis is published on IPv4 only.
    """
    assert START_REDIS.index("SamDesk-Canvas") < START_REDIS.index(
        "from supervisor.redis_provision import"
    )
    assert "SamDesk-Contracts" in START_REDIS
    assert "sys.path" in START_REDIS
    assert "resolve_redis_url()" in START_REDIS
    assert "redis://localhost:6379/0" not in START_REDIS


def test_stack_helpers_target_compose() -> None:
    assert "docker-compose.yml" in UP
    assert '"up", "--build", "-d"' in UP
    assert "docker-compose.yml" in DOWN
    assert '"down"' in DOWN
    assert "taskkill" not in DOWN


def test_launch_opens_selkies_without_forcing_rebuild() -> None:
    assert "docker-compose.yml" in LAUNCH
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
    scripts = str(ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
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
