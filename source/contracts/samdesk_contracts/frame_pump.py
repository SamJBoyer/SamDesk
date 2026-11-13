"""Shared per-frame pump so every embedded FE can drain its UI queue.

It ticks one of two ways:

* Engine-driven. The SamDesk Engine calls ``claim()`` when it boots and
  ``tick()`` once per frame, so every rendered frame runs each callback exactly
  once, at a known point before the frame renders.
* Self-armed. With no engine (a bare DPG context: node previews, pump tests)
  ``register`` arms a Dear PyGui frame callback that re-arms itself each frame.

Each tick first delivers finished ``offload`` work, so a worker's result lands
on the frame thread before any node drains its own queue.
"""

from __future__ import annotations

from typing import Callable

from samdesk_contracts import offload
from samdesk_contracts.node_logging import clear_fe_error, log_fe_error

_callbacks: list[Callable[[], None]] = []
_armed = False
_claimed = False


def _callback_name(callback: Callable[[], None]) -> str:
    """Stable label for one registered callback.

    A later callback that returns must not clear a different callback's
    failure, so the label includes the owner. Two copies of the same method
    stay distinct.
    """
    func = getattr(callback, "__func__", None)
    owner = getattr(callback, "__self__", None)
    if func is None:
        call = getattr(type(callback), "__call__", None)
        if call is not None and call is not object.__call__:
            func = call
            owner = callback
    qual = ""
    if func is not None:
        qual = str(getattr(func, "__qualname__", "") or getattr(func, "__name__", ""))
    label = qual or "callback"
    if owner is None:
        return label
    return f"{type(owner).__name__}.{label}@{id(owner):x}"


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
    offload.drain()
    for cb in list(_callbacks):
        name = _callback_name(cb)
        try:
            cb()
        except Exception as exc:
            # The node may already have painted a failure. The canvas log
            # still needs the traceback; a repeat on later frames is one line.
            log_fe_error(name, f"frame callback failed: {exc}", exc)
        else:
            clear_fe_error(name)


def reset() -> None:
    """Drop all callbacks, disarm, and release the engine claim.

    Module state outlives ``destroy_context()``, so without this a second
    context in the same process stays armed with callbacks bound to widgets
    that no longer exist and never gets a pump tick.
    """
    global _armed, _claimed
    offload.reset()
    _callbacks.clear()
    _armed = False
    _claimed = False
