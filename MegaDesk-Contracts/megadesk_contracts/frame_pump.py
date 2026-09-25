"""Shared Dear PyGui frame pump so multiple embedded FE tools can drain UI."""

from __future__ import annotations

from typing import Callable

from megadesk_contracts.node_logging import clear_fe_error, log_fe_error

_callbacks: list[Callable[[], None]] = []
_armed = False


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
    import dearpygui.dearpygui as dpg

    global _armed
    if callback not in _callbacks:
        _callbacks.append(callback)
    if _armed:
        return
    _armed = True

    def _pump() -> None:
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


def reset() -> None:
    """Drop all callbacks and disarm — call on DPG context teardown.

    Module state outlives ``destroy_context()``, so without this a second
    context in the same process stays armed with callbacks bound to widgets
    that no longer exist and never gets a pump tick.
    """
    global _armed
    _callbacks.clear()
    _armed = False
