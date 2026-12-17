"""Start a virtual X display, stream it with Selkies WebRTC, then canvas."""

from __future__ import annotations

import importlib.util
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

WORKSPACE = Path(os.environ.get("SAMDESK_WORKSPACE", "/workspace"))


def code_root(workspace: Path | None = None) -> Path:
    """``source/`` when the mount is the checkout; the mount itself otherwise."""
    root = workspace or WORKSPACE
    nested = root / "source"
    if (nested / "canvas" / "samdesk_canvas").is_dir():
        return nested
    return root


SOURCE = Path(os.environ.get("SAMDESK_SOURCE_ROOT", str(code_root())))
PYTHON = os.environ.get("SAMDESK_PYTHON", "/opt/samdesk/bin/python")
SELKIES_BIN = os.environ.get("SELKIES_BIN", "/opt/selkies-venv/bin/selkies")


def current_display() -> str:
    return os.environ.get("DISPLAY") or ":99"


def _env_flag(name: str, default: str = "true") -> str:
    value = os.environ.get(name, default).strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return "true"
    return "false"


def _display_number(display: str) -> str:
    name = display.split(",")[0]
    if name.startswith(":"):
        name = name[1:]
    return name.split(".")[0]


def _lock_path(display: str) -> Path:
    return Path(f"/tmp/.X{_display_number(display)}-lock")


def _x11_dir() -> Path:
    return Path("/tmp/.X11-unix")


def _x11_socket(display: str) -> Path:
    return _x11_dir() / f"X{_display_number(display)}"


def _display_ready(display: str) -> bool:
    return _lock_path(display).exists()


def display_is_open(display: str) -> bool:
    try:
        result = subprocess.run(
            ["xdpyinfo", "-display", display],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2,
            check=False,
        )
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False


def _clear_stale_display(display: str) -> None:
    _lock_path(display).unlink(missing_ok=True)
    try:
        _x11_socket(display).unlink(missing_ok=True)
    except OSError:
        pass


def wait_port(host: str, port: int, timeout: float = 8.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"nothing listening on {host}:{port}")


def screen_size() -> str:
    spec = (os.environ.get("SAMDESK_SCREEN") or "").strip()
    if spec:
        return spec
    width = os.environ.get("SCREEN_WIDTH", "1920")
    height = os.environ.get("SCREEN_HEIGHT", "1080")
    return f"{width}x{height}x24"


def xvfb_command(display: str, size: str) -> list[str]:
    return [
        "Xvfb",
        display,
        "-screen",
        "0",
        size,
        "-ac",
        "-nolisten",
        "tcp",
        "+extension",
        "COMPOSITE",
        "+extension",
        "DAMAGE",
        "+extension",
        "GLX",
        "+extension",
        "RANDR",
        "+extension",
        "RENDER",
        "+extension",
        "MIT-SHM",
        "+extension",
        "XFIXES",
        "+extension",
        "XTEST",
        "+render",
        "-noreset",
    ]


def selkies_port() -> int:
    return int(os.environ.get("SELKIES_PORT", "8080"))


def selkies_command() -> list[str]:
    mux = int(os.environ.get("SELKIES_WEBRTC_UDP_MUX_PORT", "15900"))
    tcp_mux = int(os.environ.get("SELKIES_WEBRTC_TCP_MUX_PORT", str(mux)))
    encoder = (os.environ.get("SELKIES_ENCODER") or "").strip() or "h264enc"
    return [
        SELKIES_BIN,
        "--addr=0.0.0.0",
        f"--port={selkies_port()}",
        f"--mode={os.environ.get('SELKIES_MODE', 'webrtc')}",
        "--enable-https=false",
        "--enable-basic-auth=false",
        f"--enable-dual-mode={_env_flag('SELKIES_ENABLE_DUAL_MODE')}",
        f"--use-cpu={_env_flag('SELKIES_USE_CPU')}",
        f"--encoder={encoder}",
        f"--enable-resize={_env_flag('SELKIES_ENABLE_RESIZE')}",
        f"--audio-enabled={_env_flag('SELKIES_AUDIO_ENABLED', 'false')}",
        f"--second-screen={_env_flag('SELKIES_SECOND_SCREEN', 'false')}",
        f"--gamepad-enabled={_env_flag('SELKIES_GAMEPAD_ENABLED', 'false')}",
        f"--web-root={os.environ.get('SELKIES_WEB_ROOT', '/opt/selkies_web')}",
        f"--webrtc-udp-mux-port={mux}",
        f"--webrtc-tcp-mux-port={tcp_mux}",
        f"--webrtc-ice-lite={_env_flag('SELKIES_WEBRTC_ICE_LITE')}",
        f"--webrtc-public-ip={os.environ.get('SELKIES_WEBRTC_PUBLIC_IP', '127.0.0.1')}",
    ]


def pulseaudio_command() -> list[str]:
    return [
        "pulseaudio",
        "--exit-idle-time=-1",
        "--disallow-exit",
        "--disable-shm=true",
        "--log-target=stderr",
    ]


def _spawn(cmd: list[str], log_path: Path) -> subprocess.Popen:
    log = log_path.open("wb")
    try:
        return subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT)
    finally:
        log.close()


def start_xvfb() -> subprocess.Popen | None:
    display = current_display()
    if display_is_open(display):
        return None
    _x11_dir().mkdir(mode=0o1777, exist_ok=True)
    if _display_ready(display):
        _clear_stale_display(display)
    log_path = Path("/tmp/xvfb.log")
    proc = _spawn(xvfb_command(display, screen_size()), log_path)
    deadline = time.time() + 8
    while time.time() < deadline:
        if display_is_open(display):
            return proc
        if proc.poll() is not None:
            detail = log_path.read_text(errors="replace")[-2000:] if log_path.exists() else ""
            raise RuntimeError(f"Xvfb exited before opening {display}\n{detail}")
        time.sleep(0.05)
    proc.kill()
    detail = log_path.read_text(errors="replace")[-2000:] if log_path.exists() else ""
    raise RuntimeError(f"Xvfb failed to open {display}\n{detail}")


def start_pulseaudio() -> subprocess.Popen | None:
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
    pulse_dir = Path(os.environ.get("PULSE_RUNTIME_PATH", str(runtime / "pulse")))
    pulse_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("XDG_RUNTIME_DIR", str(runtime))
    os.environ.setdefault("PULSE_RUNTIME_PATH", str(pulse_dir))
    os.environ.setdefault("PULSE_SERVER", f"unix:{pulse_dir / 'native'}")
    log_path = Path("/tmp/pulseaudio.log")
    proc = _spawn(pulseaudio_command(), log_path)
    deadline = time.time() + 3
    while time.time() < deadline:
        if (pulse_dir / "native").exists():
            return proc
        if proc.poll() is not None:
            detail = log_path.read_text(errors="replace")[-2000:] if log_path.exists() else ""
            raise RuntimeError(f"PulseAudio exited before opening native socket\n{detail}")
        time.sleep(0.05)
    if proc.poll() is not None:
        detail = log_path.read_text(errors="replace")[-2000:] if log_path.exists() else ""
        raise RuntimeError(f"PulseAudio exited before opening native socket\n{detail}")
    return proc


LOCAL_REDIS_URL = "redis://127.0.0.1:6379/0"


def redis_server_command() -> list[str]:
    """``redis-server`` for this container.

    Bind every interface so the compose publish (``127.0.0.1:6379`` on the
    host) can reach it. Docker's proxy does not arrive on container loopback.
    The host publish is what keeps Redis off other host interfaces, and the
    compose ``bus`` network (canvas and redis-insight only) keeps it away from
    the internet-facing ``server`` container. There is no password.
    Persistence is off: the bus is recreated with the container.
    """
    return [
        "redis-server",
        "--bind",
        "0.0.0.0",
        "--port",
        "6379",
        "--protected-mode",
        "no",
        "--daemonize",
        "no",
        "--appendonly",
        "no",
        "--save",
        "",
        "--dir",
        "/tmp",
    ]


def _redis_log(log_path: Path) -> str:
    return log_path.read_text(errors="replace")[-2000:] if log_path.exists() else ""


def start_redis() -> subprocess.Popen:
    """Start this container's Redis. There is no external server to attach to."""
    log_path = Path("/tmp/redis.log")
    proc = _spawn(redis_server_command(), log_path)
    deadline = time.time() + 15
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(
                "redis-server exited before accepting connections\n"
                + _redis_log(log_path)
            )
        try:
            with socket.create_connection(("127.0.0.1", 6379), timeout=0.2):
                return proc
        except OSError:
            time.sleep(0.05)
    if proc.poll() is None:
        proc.kill()
    raise RuntimeError(
        "redis-server failed to listen on 127.0.0.1:6379\n" + _redis_log(log_path)
    )


def start_selkies() -> subprocess.Popen:
    proc = _spawn(selkies_command(), Path("/tmp/selkies.log"))
    try:
        wait_port("127.0.0.1", selkies_port(), timeout=30)
    except RuntimeError:
        proc.kill()
        log = Path("/tmp/selkies.log")
        detail = log.read_text(errors="replace")[-2000:] if log.exists() else ""
        raise RuntimeError(f"selkies failed to start\n{detail}") from None
    return proc


def canvas_pythonpath(workspace: Path | None = None) -> str:
    """Import path for the core packages and every node manifest in the worktree."""
    root = Path(os.environ.get("SAMDESK_SOURCE_ROOT", str(code_root(workspace))))
    os.environ["SAMDESK_SOURCE_ROOT"] = str(root)
    contracts = root / "contracts"
    if str(contracts) not in sys.path:
        sys.path.insert(0, str(contracts))
    from samdesk_contracts.discovery import apply_import_path

    return apply_import_path()


def start_canvas() -> subprocess.Popen:
    workspace = Path(os.environ.get("SAMDESK_WORKSPACE", str(WORKSPACE)))
    pythonpath = canvas_pythonpath(workspace)
    env = os.environ.copy()
    env["PYTHONPATH"] = pythonpath
    env["DISPLAY"] = current_display()
    env.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")
    env.setdefault("GLFW_PLATFORM", "X11")
    env.setdefault("SAMDESK_FILL_DISPLAY", "1")
    env.setdefault("SAMDESK_VIEWPORT_DECORATED", "0")
    size = screen_size()
    try:
        width, height = size.lower().split("x")[0], size.lower().split("x")[1]
        env.setdefault("SAMDESK_VIEWPORT_WIDTH", width)
        env.setdefault("SAMDESK_VIEWPORT_HEIGHT", height)
    except (IndexError, ValueError):
        pass
    python = env.get("SAMDESK_PYTHON", PYTHON)
    source = Path(env.get("SAMDESK_SOURCE_ROOT", str(SOURCE)))
    package = source / "canvas" / "samdesk_canvas"
    if not (package / "__main__.py").is_file():
        raise RuntimeError(f"samdesk_canvas not found at {package}")
    if not Path(python).is_file():
        raise RuntimeError(f"SAMDESK python not found at {python}")
    return subprocess.Popen([python, "-m", "samdesk_canvas"], env=env, cwd=str(source))


# How long the canvas gets to shut down after SIGTERM before it is killed.
# Below compose's ``stop_grace_period`` so this script, not Docker's SIGKILL,
# decides; the Engine stops its panels, the Supervisor, and every back-end.
CANVAS_STOP_TIMEOUT = float(os.environ.get("SAMDESK_CANVAS_STOP_TIMEOUT", "25"))
STOP_SIGNALS = ("SIGTERM", "SIGINT", "SIGHUP")


class StopForwarder:
    """Pass a container stop to the canvas, and only the canvas.

    tini (PID 1) signals this script alone. Without a handler Python dies on
    SIGTERM at once, tini exits, and the kernel kills the canvas before its
    Engine logs ``Supervisor stopping`` or stops a back-end. Here the signal
    becomes SIGTERM to the canvas; Redis, Xvfb, and Selkies keep running so
    the Engine can still reach Redis while it shuts down.
    """

    def __init__(self) -> None:
        self.child: subprocess.Popen | None = None
        self.stopping = False
        self.deadline = 0.0

    def install(self) -> None:
        import signal

        for name in STOP_SIGNALS:
            sig = getattr(signal, name, None)
            if sig is not None:
                signal.signal(sig, self.handle)

    def handle(self, signum, _frame=None) -> None:
        if not self.stopping:
            self.stopping = True
            self.deadline = time.monotonic() + CANVAS_STOP_TIMEOUT
        self.forward()

    def forward(self) -> None:
        import signal

        child = self.child
        if child is not None and child.poll() is None:
            try:
                child.send_signal(signal.SIGTERM)
            except OSError:
                pass

    def wait(self, child: subprocess.Popen) -> int:
        """Wait for the canvas. After a stop, kill it once the timeout passes."""
        self.child = child
        if self.stopping:
            self.forward()
        while True:
            try:
                return child.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                pass
            if self.stopping and time.monotonic() >= self.deadline:
                print(
                    f"samdesk canvas did not stop within {CANVAS_STOP_TIMEOUT:.0f}s; killing it",
                    file=sys.stderr,
                    flush=True,
                )
                child.kill()
                return child.wait()


def _splash_path() -> Path | None:
    """Bind-mounted splash first, then the copy baked in beside this script."""
    candidates: list[Path] = []
    source = os.environ.get("SAMDESK_SOURCE_ROOT", "").strip()
    if source:
        candidates.append(Path(source) / "docker" / "splash.py")
    workspace = Path(os.environ.get("SAMDESK_WORKSPACE", str(WORKSPACE)))
    candidates.append(code_root(workspace) / "docker" / "splash.py")
    here = Path(__file__).resolve().parent
    candidates.append(here / "splash.py")
    candidates.append(here / "samdesk_splash.py")
    for path in candidates:
        if path.is_file():
            return path
    return None


def _load_splash():
    path = _splash_path()
    if path is None:
        return None
    spec = importlib.util.spec_from_file_location("samdesk_boot_splash", path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def show_boot_splash() -> threading.Thread | None:
    """Paint the boot plate before the canvas imports. Never fatal.

    A browser that connects while the canvas is still starting reads this
    framebuffer. The root is true black until the plate is painted, and
    Selkies hides its status line once the peer is up, so that black frame
    looks like a dropped stream.
    """
    try:
        module = _load_splash()
    except Exception as exc:
        print(f"boot splash skipped: {exc}", file=sys.stderr)
        return None
    if module is None:
        print("boot splash skipped: splash.py not found", file=sys.stderr)
        return None
    display = current_display()
    try:
        shown = module.paint_splash(display)
    except Exception as exc:
        print(f"boot splash skipped: {exc}", file=sys.stderr)
        shown = None
    watch = getattr(module, "watch_splash", None)
    if watch is None:
        return None
    thread = threading.Thread(
        target=watch,
        args=(display, shown),
        name="samdesk-splash",
        daemon=True,
    )
    thread.start()
    return thread


def lock_secrets_dir(path: Path | None = None) -> bool:
    """Make ``/run/secrets`` root-only, so the unprivileged ``agent`` user cannot read it.

    Compose writes file secrets mode 0444; the directory mode is what keeps
    other users out. Returns False when there is nothing to lock or it cannot be.
    """
    target = path or Path(os.environ.get("SAMDESK_SECRETS_DIR", "/run/secrets"))
    try:
        if not target.is_dir():
            return False
        target.chmod(0o700)
        return True
    except OSError:
        return False


def main() -> int:
    stopper = StopForwarder()
    stopper.install()
    lock_secrets_dir()
    os.environ["DISPLAY"] = current_display()
    os.environ.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")
    os.environ.setdefault("GLFW_PLATFORM", "X11")
    os.environ.setdefault("GALLIUM_DRIVER", "llvmpipe")
    os.environ.setdefault("MESA_GL_VERSION_OVERRIDE", "3.3")
    workspace = Path(os.environ.get("SAMDESK_WORKSPACE", str(WORKSPACE)))
    (workspace / "graphs").mkdir(parents=True, exist_ok=True)
    (workspace / "output" / "logs").mkdir(parents=True, exist_ok=True)
    os.chdir(workspace)

    start_xvfb()
    show_boot_splash()
    start_pulseaudio()
    os.environ["REDIS_URL"] = LOCAL_REDIS_URL
    start_redis()
    if stopper.stopping:
        return 0
    canvas = start_canvas()
    stopper.child = canvas
    deadline = time.time() + 5
    while time.time() < deadline and not stopper.stopping:
        if canvas.poll() is not None:
            raise RuntimeError(f"SamDesk exited before Selkies started (code {canvas.returncode})")
        time.sleep(0.05)
    if not stopper.stopping:
        start_selkies()
    return stopper.wait(canvas)


if __name__ == "__main__":
    raise SystemExit(main())
