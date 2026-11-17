"""``Engine.call_on_frame``: the one door from other threads to the frame thread."""

from __future__ import annotations

import threading
import time

import pytest

pytestmark = pytest.mark.canvas


def _in_thread(fn):
    """Run ``fn`` on a worker; return ``(thread, box)`` where box gets result / error."""
    box: dict = {}

    def run() -> None:
        try:
            box["result"] = fn()
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, box


def _pump_until(harness, thread, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while thread.is_alive():
        assert time.monotonic() < deadline, "worker never finished"
        harness.pump(1)
    thread.join()


def test_runs_on_the_frame_thread_and_returns_the_result(harness) -> None:
    engine = harness.engine
    frame = threading.get_ident()
    seen: list[int] = []

    def work(a, b):
        seen.append(threading.get_ident())
        return a + b

    thread, box = _in_thread(lambda: engine.call_on_frame(work, 2, 3))
    _pump_until(harness, thread)
    assert box == {"result": 5}
    assert seen == [frame]


def test_runs_at_the_top_of_the_next_step(harness) -> None:
    engine = harness.engine
    frames_seen: list[int] = []
    thread, box = _in_thread(lambda: engine.call_on_frame(lambda: frames_seen.append(engine.frames)))
    while not engine._frame_calls:
        time.sleep(0.001)
    before = engine.frames
    harness.pump(1)
    thread.join(5)
    # It ran inside that one step, before the step rendered and counted itself.
    assert frames_seen == [before]


def test_an_exception_is_raised_in_the_caller(harness) -> None:
    engine = harness.engine

    def boom():
        raise KeyError("nope")

    thread, box = _in_thread(lambda: engine.call_on_frame(boom))
    _pump_until(harness, thread)
    assert isinstance(box["error"], KeyError)
    # The frame loop survived it.
    assert harness.pump(1) == 1


def test_times_out_when_the_frame_loop_does_not_run_and_never_runs_late(harness) -> None:
    engine = harness.engine
    ran: list[int] = []
    thread, box = _in_thread(lambda: engine.call_on_frame(lambda: ran.append(1), timeout=0.2))
    thread.join(5)
    assert isinstance(box["error"], TimeoutError)
    harness.pump(3)
    assert ran == []


def test_inline_from_the_frame_thread(harness) -> None:
    engine = harness.engine
    assert engine.on_frame_thread()
    # No pumping: a queued call would dead-lock here.
    assert engine.call_on_frame(lambda x: x * 2, 21) == 42


def test_raises_immediately_after_stop_services(harness) -> None:
    from samdesk_engine.engine import EngineStopped

    engine = harness.engine
    waiting, box = _in_thread(lambda: engine.call_on_frame(lambda: 1, timeout=30))
    while not engine._frame_calls:
        time.sleep(0.001)
    engine.stop_services()
    waiting.join(5)
    assert isinstance(box["error"], EngineStopped)

    started = time.monotonic()
    with pytest.raises(EngineStopped):
        engine.call_on_frame(lambda: 1)
    thread, box = _in_thread(lambda: engine.call_on_frame(lambda: 1, timeout=30))
    thread.join(5)
    assert isinstance(box["error"], EngineStopped)
    assert time.monotonic() - started < 2.0
