"""SamDesk Engine: the host process for every SamDesk panel.

``Engine`` is loaded on first use, so ``samdesk_engine.supervisor`` imports
without Dear PyGui (tests and headless callers).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from samdesk_engine.engine import VIEW_MENU, Engine

__all__ = ["Engine", "VIEW_MENU"]


def __getattr__(name: str) -> Any:
    if name in __all__:
        from samdesk_engine import engine

        return getattr(engine, name)
    raise AttributeError(f"module 'samdesk_engine' has no attribute {name!r}")
