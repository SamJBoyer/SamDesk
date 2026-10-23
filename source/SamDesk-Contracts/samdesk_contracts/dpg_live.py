"""Whether Dear PyGui has a context.

Asking Dear PyGui about items before ``create_context`` segfaults. Callers
check :func:`dpg_live` instead of asking the library.
"""

from __future__ import annotations

_LIVE = False
_PATCHED = False


def dpg_live() -> bool:
    """True after ``create_context`` and before ``destroy_context``."""
    _install()
    return _LIVE


def _install() -> None:
    global _PATCHED
    if _PATCHED:
        return
    _PATCHED = True
    import dearpygui.dearpygui as dpg

    raw_create = dpg.create_context
    raw_destroy = dpg.destroy_context

    def create_context(*args, **kwargs):
        global _LIVE
        result = raw_create(*args, **kwargs)
        _LIVE = True
        return result

    def destroy_context(*args, **kwargs):
        global _LIVE
        try:
            return raw_destroy(*args, **kwargs)
        finally:
            _LIVE = False

    dpg.create_context = create_context
    dpg.destroy_context = destroy_context


_install()
