"""Hotkeys for the open graph.

Ctrl+S saves the graph. Saving stores live node parameters and cables.
Dear PyGui menu shortcuts are labels only, so the key is handled here.
"""

from __future__ import annotations

from typing import Callable

import dearpygui.dearpygui as dpg

# Shown on the status strip. Keep it short — that strip is one line.
SAVE_WHISPER = "ctrl+s save"


def control_held() -> bool:
    for key in (dpg.mvKey_LControl, dpg.mvKey_RControl):
        try:
            if dpg.is_key_down(key):
                return True
        except Exception:
            continue
    return False


def is_save(key: int) -> bool:
    """True when ``key`` is S and Ctrl is held."""
    return key == dpg.mvKey_S and control_held()


def dispatch(key: int, save: Callable[[], None]) -> bool:
    """Save when ``key`` is Ctrl+S. Returns whether the chord matched.

    A field may be focused. The value in that field is part of what save stores.
    """
    if not is_save(key):
        return False
    save()
    return True
