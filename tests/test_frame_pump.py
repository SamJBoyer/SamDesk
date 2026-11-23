"""Regression tests for the shared frame pump.

Every FE in the workflow updates through a background thread → queue → per-frame
drain, and that drain is one module-global pump shared by every node on the
board. If it stops ticking, nothing on the canvas updates and no GUI test can
pass, so these run before anything boots the full canvas.

Both failures were measured, not hypothesized:

* arming at the literal frame ``1`` gives 30 ticks when registration happens
  before the first frame and **0 ticks, forever**, when it happens at frame 30;
* without a reset, module state outlives ``destroy_context()``, so a second
  context in the same process gets 0 ticks while callbacks from the destroyed
  first context stay registered.
"""

from __future__ import annotations

import contextlib
import logging
import sys
import time
from typing import Iterator

import dearpygui.dearpygui as dpg
import pytest
from samdesk_ui import frame_pump

FRAMES = 30


@contextlib.contextmanager
def dpg_session(*, width: int = 320, height: int = 240) -> Iterator[None]:
    """A minimal shown DPG context on the framebuffer origin.

    Shown rather than minimized: a minimized viewport renders no frames at
    all, which would make every measurement here read as zero.
    """
    dpg.create_context()
    dpg.create_viewport(
        title="frame pump probe", width=width, height=height, x_pos=0, y_pos=0
    )
    dpg.setup_dearpygui()
    dpg.show_viewport()
    try:
        yield
    finally:
        frame_pump.reset()
        dpg.destroy_context()


def render(frames: int = FRAMES) -> None:
    for _ in range(frames):
        dpg.render_dearpygui_frame()


def render_until(done, *, timeout: float = 2.0, max_frames: int = 400) -> None:
    """Render frames until `done()` holds, bounded by `timeout` and `max_frames`.

    Xvfb has no vsync, so `render_dearpygui_frame` can return before DPG has
    run the frame callbacks; a fixed frame count then under-counts ticks.
    """
    deadline = time.monotonic() + timeout
    for _ in range(max_frames):
        dpg.render_dearpygui_frame()
        if done():
            return
        if time.monotonic() >= deadline:
            return
        time.sleep(0.005)


class Counter:
    def __init__(self) -> None:
        self.ticks = 0

    def __call__(self) -> None:
        self.ticks += 1


@pytest.fixture(autouse=True)
def clean_pump() -> Iterator[None]:
    frame_pump.reset()
    yield
    frame_pump.reset()


@pytest.mark.canvas
def test_registration_before_the_first_frame_ticks_every_frame() -> None:
    counter = Counter()
    with dpg_session():
        frame_pump.register(counter)
        render_until(lambda: counter.ticks >= FRAMES - 2)
    assert counter.ticks >= FRAMES - 2, (
        f"expected about {FRAMES} ticks, got {counter.ticks}"
    )


@pytest.mark.canvas
def test_registration_after_the_first_frame_still_ticks() -> None:
    """The empty-board case: the first node is dropped long after frame 1.

    An absolute ``set_frame_callback(1, ...)`` schedules the pump for a frame
    that has already rendered, so it never fires — while the armed flag still
    flips, killing the pump for every node for the rest of the session.
    """
    counter = Counter()
    with dpg_session():
        render_until(lambda: dpg.get_frame_count() >= FRAMES)
        assert dpg.get_frame_count() >= FRAMES
        frame_pump.register(counter)
        render_until(lambda: counter.ticks >= FRAMES - 2)
    assert counter.ticks >= FRAMES - 2, (
        f"pump registered at frame {FRAMES} produced {counter.ticks} ticks; "
        "the pump must arm relative to the current frame, not at frame 1"
    )


@pytest.mark.canvas
def test_late_registration_reaches_callbacks_registered_earlier() -> None:
    """A node dropped later must not stop the drain of nodes already on the board."""
    first = Counter()
    second = Counter()
    with dpg_session():
        frame_pump.register(first)
        render_until(lambda: first.ticks >= 10)
        frame_pump.register(second)
        # The first callback must keep draining after the later registration.
        render_until(lambda: first.ticks >= 18 and second.ticks >= 8)
    assert first.ticks >= 18
    assert second.ticks >= 8


@pytest.mark.canvas
def test_unregister_stops_only_that_callback() -> None:
    staying = Counter()
    leaving = Counter()
    with dpg_session():
        frame_pump.register(staying)
        frame_pump.register(leaving)
        render_until(lambda: staying.ticks >= 8 and leaving.ticks >= 8)
        at_removal = leaving.ticks
        frame_pump.unregister(leaving)
        render_until(lambda: staying.ticks >= at_removal + 10)
    assert leaving.ticks == at_removal
    assert staying.ticks >= 18


@pytest.mark.canvas
@pytest.mark.skipif(
    sys.platform != "win32",
    reason="recreating a DPG context segfaults on Linux; "
    "see Docs/Bugs/canvas_context_recreate_segfault.md",
)
def test_each_context_cycle_gets_its_own_live_pump() -> None:
    """Three create/destroy cycles in one process, as a test session does.

    Without ``frame_pump.reset()`` the armed flag survives teardown, so cycles
    two and three tick zero times and stale callbacks from destroyed contexts
    accumulate — the pump logs the exception and keeps ticking.
    """
    counters: list[Counter] = []
    for cycle in range(3):
        counter = Counter()
        with dpg_session():
            frame_pump.register(counter)
            render(10)
        counters.append(counter)
        assert counter.ticks >= 8, (
            f"context cycle {cycle + 1} got {counter.ticks} pump ticks"
        )

    # Earlier cycles' callbacks must be gone, not merely idle.
    frozen = [c.ticks for c in counters]
    with dpg_session():
        frame_pump.register(Counter())
        render(10)
    assert [c.ticks for c in counters] == frozen, (
        "a callback from a destroyed context is still being pumped"
    )


@pytest.mark.canvas
def test_a_failing_callback_is_logged_and_the_pump_keeps_ticking(caplog) -> None:
    """An FE frame callback that raises is one canvas-log line, not a dead pump."""

    class Boom:
        def __init__(self) -> None:
            self.ticks = 0

        def __call__(self) -> None:
            self.ticks += 1
            raise RuntimeError("lamp broke")

    boom = Boom()
    counter = Counter()
    with dpg_session():
        frame_pump.register(boom)
        frame_pump.register(counter)
        with caplog.at_level(logging.ERROR, logger="samdesk.canvas"):
            render_until(lambda: counter.ticks >= 4 and boom.ticks >= 4)
    assert counter.ticks >= 4
    assert boom.ticks >= 4
    matches = [record for record in caplog.records if "lamp broke" in record.getMessage()]
    assert len(matches) == 1
    assert matches[0].exc_info is not None


@pytest.mark.canvas
def test_reset_clears_callbacks_and_rearms() -> None:
    dropped = Counter()
    with dpg_session():
        frame_pump.register(dropped)
        render_until(lambda: dropped.ticks >= 4)
        before = dropped.ticks
        frame_pump.reset()

        fresh = Counter()
        frame_pump.register(fresh)
        render_until(lambda: fresh.ticks >= 8)

    assert dropped.ticks == before, "reset must drop previously registered callbacks"
    assert fresh.ticks >= 8, "reset must leave the pump able to arm again"


@pytest.mark.canvas
def test_claim_stops_the_self_armed_chain() -> None:
    """Once the engine claims the pump, only ``tick()`` runs callbacks.

    Otherwise a chain armed before the claim would tick every callback twice
    per frame.
    """
    counter = Counter()
    with dpg_session():
        frame_pump.register(counter)
        render_until(lambda: counter.ticks >= 3)
        assert counter.ticks >= 3
        frame_pump.claim()
        render(2)
        at_claim = counter.ticks
        render(10)
        assert counter.ticks == at_claim
        frame_pump.tick()
        assert counter.ticks == at_claim + 1
