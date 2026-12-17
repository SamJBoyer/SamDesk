import importlib.util
import socket
import threading
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1] / "source"
_SPEC = importlib.util.spec_from_file_location(
    "samdesk_docker_entrypoint", ROOT / "docker" / "entrypoint.py"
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
    monkeypatch.delenv("SELKIES_ENCODER", raising=False)
    cmd = entrypoint.selkies_command()
    assert cmd[0].endswith("selkies")
    assert "--addr=0.0.0.0" in cmd
    assert "--port=8080" in cmd
    assert "--mode=webrtc" in cmd
    assert "--enable-https=false" in cmd
    assert "--use-cpu=true" in cmd
    assert "--encoder=h264enc" in cmd
    assert "--web-root=/opt/selkies_web" in cmd


def test_selkies_encoder_reads_env(monkeypatch) -> None:
    monkeypatch.setenv("SELKIES_ENCODER", "x264enc")
    assert "--encoder=x264enc" in entrypoint.selkies_command()


def test_selkies_encoder_blank_defaults_to_h264enc(monkeypatch) -> None:
    monkeypatch.setenv("SELKIES_ENCODER", "  ")
    assert "--encoder=h264enc" in entrypoint.selkies_command()


def test_selkies_advertises_muxed_ice_for_docker_desktop(monkeypatch) -> None:
    monkeypatch.setenv("SELKIES_WEBRTC_UDP_MUX_PORT", "15900")
    monkeypatch.setenv("SELKIES_WEBRTC_TCP_MUX_PORT", "15900")
    monkeypatch.setenv("SELKIES_WEBRTC_PUBLIC_IP", "127.0.0.1")
    cmd = entrypoint.selkies_command()
    assert "--webrtc-udp-mux-port=15900" in cmd
    assert "--webrtc-tcp-mux-port=15900" in cmd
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


def test_spawn_closes_parent_log_handle(tmp_path: Path) -> None:
    log_path = tmp_path / "child.log"
    fake = mock.Mock()
    opened = mock.MagicMock()
    with mock.patch.object(Path, "open", return_value=opened) as open_mock:
        with mock.patch.object(entrypoint.subprocess, "Popen", return_value=fake) as popen:
            proc = entrypoint._spawn(["true"], log_path)
    assert proc is fake
    open_mock.assert_called_once_with("wb")
    popen.assert_called_once()
    assert popen.call_args.kwargs["stdout"] is opened
    assert popen.call_args.kwargs["stderr"] is entrypoint.subprocess.STDOUT
    opened.close.assert_called_once()


def test_start_pulseaudio_raises_when_process_exits(tmp_path: Path, monkeypatch) -> None:
    pulse_dir = tmp_path / "pulse"
    log_path = tmp_path / "pulseaudio.log"
    log_path.write_text("pulse failed\n", encoding="utf-8")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("PULSE_RUNTIME_PATH", str(pulse_dir))

    fake = mock.Mock()
    fake.poll.return_value = 1
    real_path = entrypoint.Path

    def path_factory(arg, *args, **kwargs):
        if str(arg) == "/tmp/pulseaudio.log":
            return log_path
        return real_path(arg, *args, **kwargs)

    with mock.patch.object(entrypoint, "Path", side_effect=path_factory):
        with mock.patch.object(entrypoint, "_spawn", return_value=fake):
            with pytest.raises(RuntimeError, match="PulseAudio exited") as excinfo:
                entrypoint.start_pulseaudio()
    assert "pulse failed" in str(excinfo.value)


def test_start_pulseaudio_returns_when_socket_exists(tmp_path: Path, monkeypatch) -> None:
    pulse_dir = tmp_path / "pulse"
    pulse_dir.mkdir(parents=True)
    (pulse_dir / "native").touch()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("PULSE_RUNTIME_PATH", str(pulse_dir))

    fake = mock.Mock()
    fake.poll.return_value = None
    with mock.patch.object(entrypoint, "_spawn", return_value=fake):
        assert entrypoint.start_pulseaudio() is fake


def test_redis_server_listens_for_the_published_port() -> None:
    cmd = entrypoint.redis_server_command()
    assert cmd[0] == "redis-server"
    assert cmd[cmd.index("--bind") + 1] == "0.0.0.0"
    assert cmd[cmd.index("--port") + 1] == "6379"
    assert cmd[cmd.index("--protected-mode") + 1] == "no"
    assert cmd[cmd.index("--daemonize") + 1] == "no"
    assert cmd[cmd.index("--appendonly") + 1] == "no"
    assert cmd[cmd.index("--save") + 1] == ""
    assert entrypoint.LOCAL_REDIS_URL == "redis://127.0.0.1:6379/0"


def test_splash_path_prefers_the_mounted_source_tree(tmp_path: Path, monkeypatch) -> None:
    source = tmp_path / "source"
    (source / "docker").mkdir(parents=True)
    splash = source / "docker" / "splash.py"
    splash.write_text("# mounted\n", encoding="utf-8")
    monkeypatch.setenv("SAMDESK_SOURCE_ROOT", str(source))
    monkeypatch.setenv("SAMDESK_WORKSPACE", str(tmp_path / "missing"))
    assert entrypoint._splash_path() == splash


def test_splash_path_falls_back_to_the_script_beside_the_entrypoint(monkeypatch) -> None:
    monkeypatch.delenv("SAMDESK_SOURCE_ROOT", raising=False)
    monkeypatch.setenv("SAMDESK_WORKSPACE", "/no/such/samdesk-workspace")
    assert entrypoint._splash_path() == Path(entrypoint.__file__).resolve().parent / "splash.py"


def test_show_boot_splash_paints_then_watches(tmp_path: Path, monkeypatch) -> None:
    log = tmp_path / "seen.txt"
    docker = tmp_path / "docker"
    docker.mkdir()
    (docker / "splash.py").write_text(
        "def paint_splash(display=None):\n"
        f"    open({str(log)!r}, 'a', encoding='utf-8').write(f'paint {{display}}\\n')\n"
        "    return (32, 32)\n"
        "def watch_splash(display=None, shown=None):\n"
        f"    open({str(log)!r}, 'a', encoding='utf-8').write(f'watch {{display}} {{shown}}\\n')\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SAMDESK_SOURCE_ROOT", str(tmp_path))
    monkeypatch.setenv("DISPLAY", ":7")
    thread = entrypoint.show_boot_splash()
    assert thread is not None
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert log.read_text(encoding="utf-8") == "paint :7\nwatch :7 (32, 32)\n"


def test_show_boot_splash_is_not_fatal_when_the_module_is_missing(monkeypatch, capsys) -> None:
    monkeypatch.setattr(entrypoint, "_splash_path", lambda: None)
    assert entrypoint.show_boot_splash() is None
    assert "splash.py not found" in capsys.readouterr().err


def test_start_redis_raises_when_the_process_exits(tmp_path: Path) -> None:
    log_path = tmp_path / "redis.log"
    log_path.write_text("redis failed\n", encoding="utf-8")
    fake = mock.Mock()
    fake.poll.return_value = 1
    real_path = entrypoint.Path

    def path_factory(arg, *args, **kwargs):
        if str(arg) == "/tmp/redis.log":
            return log_path
        return real_path(arg, *args, **kwargs)

    with mock.patch.object(entrypoint, "Path", side_effect=path_factory):
        with mock.patch.object(entrypoint, "_spawn", return_value=fake):
            with pytest.raises(RuntimeError, match="exited before accepting") as excinfo:
                entrypoint.start_redis()
    fake.kill.assert_not_called()
    assert "redis failed" in str(excinfo.value)
