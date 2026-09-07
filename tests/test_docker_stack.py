"""Static checks for the operator Docker stack (no daemon required)."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
DOCKERFILE = (ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
ENTRYPOINT = (ROOT / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
NOVNC = (ROOT / "docker" / "novnc-index.html").read_text(encoding="utf-8")
CANVAS_MAIN = (ROOT / "MegaDesk-Canvas" / "main.py").read_text(encoding="utf-8")
START_REDIS = (ROOT / "scripts" / "start_redis.py").read_text(encoding="utf-8")
STOP_REDIS = (ROOT / "scripts" / "stop_redis.py").read_text(encoding="utf-8")


def test_compose_runs_canvas_and_redis() -> None:
    assert "container_name: megadesk-redis" in COMPOSE
    assert "container_name: megadesk-canvas" in COMPOSE
    assert "REDIS_URL: redis://redis:6379/0" in COMPOSE
    assert "127.0.0.1:6379:6379" in COMPOSE
    assert "127.0.0.1:6080:6080" in COMPOSE
    assert "dockerfile: docker/Dockerfile" in COMPOSE


def test_compose_does_not_publish_on_all_interfaces() -> None:
    assert '"6379:6379"' not in COMPOSE
    assert '"6080:6080"' not in COMPOSE
    assert "0.0.0.0" not in COMPOSE


def test_canvas_image_uses_megadesk_and_novnc() -> None:
    assert "ENV_NAME=MEGADESK" in DOCKERFILE
    assert "novnc" in DOCKERFILE
    assert "x11vnc" in DOCKERFILE
    assert "xvfb" in DOCKERFILE
    assert "tini" in DOCKERFILE
    assert "docker.sock" not in DOCKERFILE
    assert "privileged" not in DOCKERFILE.lower()
    assert "refresh_nodes.py" in DOCKERFILE


def test_entrypoint_starts_display_then_canvas() -> None:
    assert "Xvfb" in ENTRYPOINT
    assert "x11vnc" in ENTRYPOINT
    assert "websockify" in ENTRYPOINT
    assert "main.py" in ENTRYPOINT
    assert "MEGADESK_VIEWPORT_DECORATED" in ENTRYPOINT
    assert "MEGADESK_FRAME_PACE_MS" in ENTRYPOINT
    assert "1920" in ENTRYPOINT
    assert "1080" in ENTRYPOINT


def test_novnc_fills_the_browser() -> None:
    assert "scaleViewport = true" in NOVNC
    assert "autoscaleFill" in NOVNC
    assert "_scaleX" in NOVNC
    assert "MutationObserver" not in NOVNC
    assert 'id="screen"' in NOVNC
    assert "/usr/share/novnc/vnc.html" in DOCKERFILE
    assert "-pointer_mode 1" in ENTRYPOINT
    assert "-cursor most" in ENTRYPOINT


def test_undecorated_viewport_fills_xvfb() -> None:
    assert '{"x_pos": 0, "y_pos": 0}' in CANVAS_MAIN
    assert "maximize_viewport" in CANVAS_MAIN


def test_redis_scripts_target_compose_redis_only() -> None:
    assert "docker-compose.yml" in START_REDIS
    assert '"up", "-d", "redis"' in START_REDIS
    assert "docker-compose.redis.yml" not in START_REDIS
    assert "docker-compose.yml" in STOP_REDIS
    assert '"rm", "-sf", "redis"' in STOP_REDIS
    assert '["docker", "compose", "-f", str(COMPOSE_FILE), "down"]' not in STOP_REDIS
