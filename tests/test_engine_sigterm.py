"""SIGTERM (``docker compose down``) shuts the Engine down in order.

The handler only sets a flag; the frame loop sees it and ``shutdown()`` runs
on the frame thread, which stops the Supervisor and its back-ends and writes
``Supervisor stopping`` to ``supervisor.md``. The container entrypoint passes
the signal to the canvas and waits for it.
"""

from __future__ import annotations

import importlib.util
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from samdesk_contracts import BeSpec, SupervisorClient
from samdesk_contracts.log_session import session_log_path
from samdesk_contracts.node_runtime import pid_is_alive
from samdesk_contracts.supervisor_client import (
    RUNNINGNODES_PREFIX,
    SUPERVISOR_SINGLETON_KEY,
)

SLEEPER = [sys.executable, "-c", "import time; time.sleep(120)"]

ROOT = Path(__file__).resolve().parents[1] / "source"
_SPEC = importlib.util.spec_from_file_location(
    "samdesk_docker_entrypoint_sigterm", ROOT / "docker" / "entrypoint.py"
)
entrypoint = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(entrypoint)


def _wait(predicate, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return bool(predicate())


@pytest.fixture
def sleeper_backend(monkeypatch):
    spec = BeSpec(name="Sleeper", argv=list(SLEEPER))
    monkeypatch.setattr(
        "samdesk_engine.supervisor.executor.discover_backends",
        lambda: {"Sleeper": spec},
    )
    return spec


@pytest.fixture
def keep_sigterm():
    """Whatever a test does, the pytest process keeps its own SIGTERM handler."""
    previous = signal.getsignal(signal.SIGTERM)
    yield previous
    signal.signal(signal.SIGTERM, previous)


@pytest.mark.redis
def test_sigterm_stops_the_supervisor_and_its_backends(
    redis_client, sleeper_backend, keep_sigterm
) -> None:
    """``main()``'s path: handlers installed, services started, then SIGTERM."""
    from samdesk_engine import Engine

    engine = Engine([], start_supervisor=True)
    assert engine.install_signal_handlers()
    engine.start_services()
    supervisor_md = session_log_path("supervisor")
    try:
        assert engine.supervisor.wait_ready(10)
        SupervisorClient().launch_node("Sleeper", parameters={"MEMBER_ID": "m1"})

        def keys():
            return list(redis_client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*"))

        assert _wait(lambda: len(keys()) == 1)
        (key,) = keys()
        uid = redis_client.hget(key, "unique_id")
        pid = int(redis_client.hget(key, "PID"))

        signal.raise_signal(signal.SIGTERM)
        # The handler only asked; nothing has stopped yet.
        assert engine.stop_requested
        assert engine.supervisor.running
        assert pid_is_alive(pid)

        # The frame loop honors the flag: no first frame, straight to shutdown.
        engine.run()
    finally:
        engine.stop_services()

    assert _wait(lambda: not pid_is_alive(pid), 10)
    assert redis_client.get(SUPERVISOR_SINGLETON_KEY) is None
    assert not list(redis_client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*"))
    text = supervisor_md.read_text(encoding="utf-8")
    tail = text[text.index("Supervisor stopping") :]
    assert f"Stopped Sleeper unique_id={uid} pid={pid}" in tail
    assert "Stopped 1 back-end process(es)" in tail
    # The handler is put back once the Engine is down.
    assert signal.getsignal(signal.SIGTERM) is keep_sigterm
    assert not engine.stop_requested


def test_install_is_main_thread_only(keep_sigterm) -> None:
    import threading

    from samdesk_engine import Engine

    engine = Engine([])
    result: dict[str, bool] = {}
    worker = threading.Thread(target=lambda: result.update(ok=engine.install_signal_handlers()))
    worker.start()
    worker.join(5)
    assert result == {"ok": False}
    assert signal.getsignal(signal.SIGTERM) is keep_sigterm


@pytest.mark.canvas
def test_sigterm_mid_run_ends_the_frame_loop(keep_sigterm) -> None:
    import dearpygui.dearpygui as dpg
    from samdesk_contracts import pubsub
    from samdesk_engine import Engine
    from samdesk_ui import frame_pump
    from samdesk_ui.panel import CENTER, Panel

    class Raiser(Panel):
        panel_id = "canvas"
        slot = CENTER
        tag = "sigterm::canvas"

        def __init__(self) -> None:
            super().__init__()
            self.frames = 0
            self.closed = False

        def build(self, parent: str) -> None:
            dpg.add_text("probe", parent=parent)

        def on_frame(self, dt: float) -> None:
            self.frames += 1
            if self.frames == 3:
                signal.raise_signal(signal.SIGTERM)

        def shutdown(self) -> None:
            self.closed = True

    frame_pump.reset()
    panel = Raiser()
    engine = Engine(
        [panel],
        width=640,
        height=480,
        viewport_pos=(0, 0),
        fill_display=False,
        frame_pace_ms=0,
    )
    try:
        engine.run()
    finally:
        frame_pump.reset()
        pubsub.bind_pubsub(None)
    assert panel.frames == 3
    assert panel.closed
    assert not engine.booted
    assert signal.getsignal(signal.SIGTERM) is keep_sigterm


# --- the container entrypoint ------------------------------------------------


class _Child:
    def __init__(self, *, exits_on_term: bool = True) -> None:
        self.signals: list[int] = []
        self.killed = False
        self.code: int | None = None
        self.exits_on_term = exits_on_term

    def poll(self) -> int | None:
        return self.code

    def send_signal(self, sig: int) -> None:
        self.signals.append(sig)
        if self.exits_on_term:
            self.code = 0

    def wait(self, timeout: float | None = None) -> int:
        if self.code is None:
            if timeout is None:
                raise AssertionError("would block forever")
            time.sleep(min(timeout, 0.01))
            raise subprocess.TimeoutExpired("canvas", timeout)
        return self.code

    def kill(self) -> None:
        self.killed = True
        self.code = -9


def test_entrypoint_passes_sigterm_to_the_canvas_only() -> None:
    stopper = entrypoint.StopForwarder()
    child = _Child()
    stopper.child = child
    stopper.handle(signal.SIGTERM)
    assert stopper.stopping
    assert child.signals == [signal.SIGTERM]
    assert stopper.wait(child) == 0
    assert not child.killed


def test_entrypoint_stop_before_the_canvas_started_reaches_it() -> None:
    stopper = entrypoint.StopForwarder()
    stopper.handle(signal.SIGTERM)
    child = _Child()
    assert stopper.wait(child) == 0
    assert child.signals == [signal.SIGTERM]


def test_entrypoint_kills_a_canvas_that_overstays(monkeypatch) -> None:
    monkeypatch.setattr(entrypoint, "CANVAS_STOP_TIMEOUT", 0.2)
    stopper = entrypoint.StopForwarder()
    child = _Child(exits_on_term=False)
    stopper.child = child
    stopper.handle(signal.SIGTERM)
    assert stopper.wait(child) == -9
    assert child.killed


def test_compose_grace_outlasts_the_entrypoint_timeout() -> None:
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    canvas = text.split("\n  canvas:\n", 1)[1].split("\n  redis-insight:\n", 1)[0]
    line = next(l for l in canvas.splitlines() if "stop_grace_period:" in l)
    grace = int(line.split(":", 1)[1].strip().rstrip("s"))
    assert grace > entrypoint.CANVAS_STOP_TIMEOUT
