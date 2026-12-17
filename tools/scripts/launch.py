#!/usr/bin/env python3
"""Start the operator stack if needed, then open the Selkies web view.

    python scripts/launch.py

Does not rebuild the image (that is ``scripts/up.py``). Starts Docker Desktop
on Windows when the engine is down. Opens http://127.0.0.1:8082 when the
canvas port is reachable. A stack that is already up keeps the secrets and
folder mounts it started with; ``up.py`` recreates it with new ones. The
``server`` service (webhook receiver and ngrok) starts with the rest, or alone
beside a canvas that is already running, and the last lines name the public
address. A canvas container that is running but never answers on Selkies' port
is restarted (``compose restart canvas``); ``up -d`` would not touch it.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

from ingress_status import report as report_ingress
from ingress_status import reset as reset_ingress
from stack_env import COMPOSE_FILE, SOURCE_ROOT, compose_env, compose_files

CANVAS_HOST = "127.0.0.1"
CANVAS_PORT = 8082
CANVAS_URL = f"http://{CANVAS_HOST}:{CANVAS_PORT}"
CANVAS_CONTAINER = "samdesk-canvas"

_DOCKER_WAIT_S = 180.0
_CANVAS_WAIT_S = 90.0


def _pause_on_failure() -> None:
    if not sys.stdin.isatty():
        return
    try:
        input("Press Enter to close...")
    except EOFError:
        pass


def _docker_exe() -> str | None:
    found = shutil.which("docker")
    if found:
        return found
    extra = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Docker"
        / "Docker"
        / "resources"
        / "bin"
        / "docker.exe",
        Path(os.environ.get("ProgramW6432", r"C:\Program Files"))
        / "Docker"
        / "Docker"
        / "resources"
        / "bin"
        / "docker.exe",
    ]
    for path in extra:
        if path.is_file():
            return str(path)
    return None


def _docker_argv(*args: str) -> list[str]:
    exe = _docker_exe()
    if exe is None:
        raise FileNotFoundError("docker")
    return [exe, *args]


def _docker_ok() -> bool:
    try:
        result = subprocess.run(
            _docker_argv("info"),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return result.returncode == 0
    except Exception:
        return False


def _docker_desktop_exe() -> Path | None:
    roots = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
        Path(os.environ.get("ProgramW6432", r"C:\Program Files")),
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
        Path(os.environ.get("LOCALAPPDATA", "")),
    ]
    names = [
        Path("Docker") / "Docker" / "Docker Desktop.exe",
        Path("Docker") / "Docker Desktop.exe",
    ]
    seen: set[Path] = set()
    for root in roots:
        if not root:
            continue
        for name in names:
            path = root / name
            if path in seen:
                continue
            seen.add(path)
            if path.is_file():
                return path
    return None


def _ensure_docker() -> bool:
    if _docker_exe() is None:
        print(
            "Docker is not installed. Install Docker Desktop, then try again.",
            file=sys.stderr,
        )
        return False
    if _docker_ok():
        return True
    if sys.platform != "win32":
        print("Docker is not available. Start the Docker engine.", file=sys.stderr)
        return False

    desktop = _docker_desktop_exe()
    if desktop is None:
        print(
            "Docker is not running and Docker Desktop was not found.",
            file=sys.stderr,
        )
        return False

    print(f"Starting Docker Desktop ({desktop})...")
    try:
        subprocess.Popen(
            [str(desktop)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        print(f"Could not start Docker Desktop: {exc}", file=sys.stderr)
        return False

    deadline = time.time() + _DOCKER_WAIT_S
    while time.time() < deadline:
        if _docker_ok():
            print("Docker is ready.")
            return True
        time.sleep(2)
    print(
        f"Docker Desktop started but the engine never became ready ({int(_DOCKER_WAIT_S)}s).",
        file=sys.stderr,
    )
    return False


def _container_running(name: str) -> bool:
    try:
        result = subprocess.run(
            _docker_argv("inspect", "-f", "{{.State.Running}}", name),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except Exception:
        return False
    return result.returncode == 0 and result.stdout.strip().lower() == "true"


def _port_open() -> bool:
    try:
        with socket.create_connection((CANVAS_HOST, CANVAS_PORT), timeout=0.5):
            return True
    except OSError:
        return False


def _wait_for_canvas(timeout: float = _CANVAS_WAIT_S) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _port_open():
            return True
        time.sleep(0.5)
    return False


def _compose(args: list[str], env: dict[str, str]) -> int:
    cmd = _docker_argv("compose", *compose_files(), *args)
    result = subprocess.run(cmd, cwd=SOURCE_ROOT, env=env, check=False)
    return result.returncode


def _start_entrance() -> bool:
    """Start only ``server``; the running canvas is left as it is."""
    env, notes = compose_env()
    for line in notes:
        print(line)
    reset_ingress()
    return _compose(["up", "-d", "server"], env) == 0


def _ensure_stack() -> bool:
    if _container_running(CANVAS_CONTAINER) and _port_open():
        print(f"Canvas already running at {CANVAS_URL}")
        if not _start_entrance():
            print("could not start the server; the canvas is unaffected")
        return True

    if not COMPOSE_FILE.is_file():
        print(f"error: missing {COMPOSE_FILE}", file=sys.stderr)
        return False

    if _container_running(CANVAS_CONTAINER):
        print("Canvas container is up; waiting for Selkies...")
        if _wait_for_canvas():
            if not _start_entrance():
                print("could not start the server; the canvas is unaffected")
            return True
        # `compose up -d` would do nothing here: the container is running and
        # its config is unchanged. Restart the canvas itself.
        print("Port never opened; restarting the canvas container...")
        env, notes = compose_env()
        for line in notes:
            print(line)
        if _compose(["restart", "canvas"], env) == 0:
            if _wait_for_canvas():
                print(f"Canvas ready at {CANVAS_URL}")
                if not _start_entrance():
                    print("could not start the server; the canvas is unaffected")
                return True
            print(
                f"canvas restarted but {CANVAS_URL} never became reachable.",
                file=sys.stderr,
            )
            return False
        print("compose restart failed; trying a full start...")

    print("Starting SamDesk containers...")
    env, notes = compose_env()
    for line in notes:
        print(line)
    reset_ingress()
    if _compose(["up", "-d"], env) != 0:
        print("compose up failed; trying a rebuild...")
        if _compose(["up", "--build", "-d"], env) != 0:
            print("error: docker compose up failed", file=sys.stderr)
            return False

    if _wait_for_canvas():
        print(f"Canvas ready at {CANVAS_URL}")
        return True
    print(
        f"stack started but {CANVAS_URL} never became reachable.",
        file=sys.stderr,
    )
    return False


def main() -> int:
    if not _ensure_docker():
        return 1
    if not _ensure_stack():
        return 1
    print(f"Opening {CANVAS_URL}")
    webbrowser.open(CANVAS_URL, new=2)
    for line in report_ingress():
        print(line)
    return 0


if __name__ == "__main__":
    code = main()
    if code != 0:
        _pause_on_failure()
    raise SystemExit(code)
