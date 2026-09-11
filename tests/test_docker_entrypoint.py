import importlib.util
import socket
import threading
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location(
    "megadesk_docker_entrypoint", ROOT / "docker" / "entrypoint.py"
)
entrypoint = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(entrypoint)


def test_display_number_strips_colon_and_screen() -> None:
    assert entrypoint._display_number(":99") == "99"
    assert entrypoint._display_number(":1.0") == "1"
    assert entrypoint._lock_path(":99") == Path("/tmp/.X99-lock")


def test_empty_display_falls_back_to_99(monkeypatch) -> None:
    monkeypatch.setenv("DISPLAY", "")
    assert entrypoint.current_display() == ":99"


def test_start_xvfb_skips_when_display_already_open() -> None:
    with mock.patch.object(entrypoint, "display_is_open", return_value=True):
        with mock.patch("subprocess.Popen") as popen:
            assert entrypoint.start_xvfb() is None
            popen.assert_not_called()


def test_xvfb_enables_capture_and_input_extensions() -> None:
    cmd = entrypoint.xvfb_command(":99", "1920x1080x24")
    assert cmd[0] == "Xvfb"
    assert "GLX" in cmd
    assert "XTEST" in cmd
    assert "DAMAGE" in cmd
    assert "RANDR" in cmd
    assert "MIT-SHM" in cmd


def test_selkies_streams_webrtc_on_the_browser_port(monkeypatch) -> None:
    monkeypatch.setenv("SELKIES_PORT", "8080")
    monkeypatch.setenv("SELKIES_MODE", "webrtc")
    cmd = entrypoint.selkies_command()
    assert cmd[0].endswith("selkies")
    assert "--addr=0.0.0.0" in cmd
    assert "--port=8080" in cmd
    assert "--mode=webrtc" in cmd
    assert "--enable-https=false" in cmd
    assert "--use-cpu=true" in cmd
    assert "--encoder=h264enc" in cmd
    assert "--web-root=/opt/selkies_web" in cmd


def test_selkies_advertises_muxed_ice_for_docker_desktop(monkeypatch) -> None:
    monkeypatch.setenv("SELKIES_WEBRTC_UDP_MUX_PORT", "59000")
    monkeypatch.setenv("SELKIES_WEBRTC_TCP_MUX_PORT", "59000")
    monkeypatch.setenv("SELKIES_WEBRTC_PUBLIC_IP", "127.0.0.1")
    cmd = entrypoint.selkies_command()
    assert "--webrtc-udp-mux-port=59000" in cmd
    assert "--webrtc-tcp-mux-port=59000" in cmd
    assert "--webrtc-ice-lite=true" in cmd
    assert "--webrtc-public-ip=127.0.0.1" in cmd
    assert "--enable-dual-mode=true" in cmd


def test_wait_port_returns_when_something_accepts() -> None:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]

    def _accept() -> None:
        conn, _ = server.accept()
        conn.close()

    thread = threading.Thread(target=_accept)
    thread.start()
    try:
        entrypoint.wait_port("127.0.0.1", port, timeout=2)
    finally:
        thread.join(timeout=2)
        server.close()


def test_pulseaudio_stays_up_for_the_session() -> None:
    cmd = entrypoint.pulseaudio_command()
    assert cmd[0] == "pulseaudio"
    assert "--exit-idle-time=-1" in cmd
    assert "--disallow-exit" in cmd


def test_redis_endpoint_parses_compose_url() -> None:
    host, port = entrypoint.redis_endpoint("redis://redis:6379/0")
    assert host == "redis"
    assert port == 6379
