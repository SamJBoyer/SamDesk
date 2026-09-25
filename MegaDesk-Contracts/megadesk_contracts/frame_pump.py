"""Shared per-frame pump so every embedded FE can drain its UI queue.

It ticks one of two ways:

* Engine-driven. The MegaDesk Engine calls ``claim()`` when it boots and
  ``tick()`` once per frame, so every rendered frame runs each callback exactly
  once, at a known point before the frame renders.
* Self-armed. With no engine (a bare DPG context: node previews, pump tests)
  ``register`` arms a Dear PyGui frame callback that re-arms itself each frame.
"""

from __future__ import annotations

import logging
from typing import Callable

log = logging.getLogger("megadesk.frame_pump")

_callbacks: list[Callable[[], None]] = []
_armed = False
_claimed = False
_failed: list[Callable[[], None]] = []


def register(callback: Callable[[], None]) -> None:
    """Register a per-frame callback (idempotent arm of the shared pump)."""
    global _armed
    if callback not in _callbacks:
        _callbacks.append(callback)
    if _armed or _claimed:
        return
    import dearpygui.dearpygui as dpg

    _armed = True

    def _pump() -> None:
        if _claimed:
            return
        _run()
        if dpg.is_dearpygui_running():
            dpg.set_frame_callback(dpg.get_frame_count() + 1, _pump)

    # Relative, not the literal frame 1: an absolute arm is silently dropped when
    # the first registration happens after frame 1 (first node on an empty board).
    dpg.set_frame_callback(dpg.get_frame_count() + 1, _pump)


def unregister(callback: Callable[[], None]) -> None:
    try:
        _callbacks.remove(callback)
    except ValueError:
        pass


def claim() -> None:
    """Hand ticking to the engine. A self-armed chain stops at its next frame."""
    global _claimed
    _claimed = True


def claimed() -> bool:
    return _claimed


def tick() -> None:
    """Run every registered callback once. The engine calls this each frame."""
    _run()


def _run() -> None:
    for cb in list(_callbacks):
        try:
            cb()
        except Exception:
            # Once per callback: a drain that fails every frame would flood the log.
            if cb not in _failed:
                _failed.append(cb)
                log.exception("frame pump callback %r failed", cb)


def reset() -> None:
    """Drop all callbacks, disarm, and release the engine claim.

    Module state outlives ``destroy_context()``, so without this a second
    context in the same process stays armed with callbacks bound to widgets
    that no longer exist and never gets a pump tick.
    """
    global _armed, _claimed
    _callbacks.clear()
    _failed.clear()
    _armed = False
    _claimed = False
