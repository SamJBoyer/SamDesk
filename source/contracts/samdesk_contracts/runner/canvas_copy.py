"""What a model needs while the canvas hosts a second copy of it (until wave 5).

Until the cutover the canvas hosts the model of every member of the graph it
shows (``samdesk_ui.hosted_model``), and a graph in the running set also runs
in a graph runner. A model that acts outside the graph (dispatches or forwards
WORK, launches agents, writes to GitHub) follows **the passive-copy rule**
(``source/contracts/redis/runner.md``, "Boards / The passive-copy rule"): the
canvas copy does not act while a runner hosts the same member.

:class:`CanvasCopy` is that rule for models other than the boards (the boards
keep theirs in :class:`~samdesk_contracts.runner.board.BoardModel`):

- :meth:`CanvasCopy.set_passive` (not an action) holds the canvas host's
  answer; a runner never calls it, so a runner's copy is always active.
- ``passive_probe`` is a callable the canvas host sets; :meth:`acting_passive`
  asks it right before the model acts outside the graph, so a copy that has
  not heard the periodic answer yet still stays quiet.
- ``io`` / :meth:`CanvasCopy.io_name` resolve a helper by name on the view
  module first, so older tests that patch a name there still intercept it.

Wave 5 deletes this module with the second copy.

Pure: no Dear PyGui, no Redis client.
"""

from __future__ import annotations

import sys
from typing import Any, Callable, ClassVar, Optional

PASSIVE_NOTE = "view only · runner {graph} runs this node"


class CanvasCopy:
    """Mixin for a :class:`~samdesk_contracts.runner.model.NodeModel` (list it first)."""

    PASSIVE_NOTE: ClassVar[str] = PASSIVE_NOTE

    # The view module, set by the canvas host. ``None`` on a runner.
    io: Any = None
    # ``() -> reason or ""``, set by the canvas host. ``None`` on a runner.
    passive_probe: Optional[Callable[[], str]] = None
    _passive: str = ""

    @classmethod
    def passive_reason(cls, graph: str) -> str:
        return cls.PASSIVE_NOTE.format(graph=graph)

    def io_name(self, name: str) -> Any:
        """A helper by name: on ``io`` when a host set one, else the model's module."""
        for source in (self.io, sys.modules.get(type(self).__module__)):
            found = getattr(source, name, None) if source is not None else None
            if found is not None:
                return found
        raise AttributeError(f"{type(self).__name__} has no helper {name!r}")

    @property
    def passive(self) -> str:
        """The reason this copy is passive, ``""`` while it may act."""
        return self._passive

    def set_passive(self, reason: str) -> None:
        """The canvas host's answer: a runner hosts this member (reason) or not (``""``).

        Not an action: only the canvas host calls it.
        """
        text = str(reason or "").strip()
        if text == self._passive:
            return
        self._passive = text
        self.on_passive(text)
        changed = getattr(self, "changed", None)
        if callable(changed):
            changed()

    def on_passive(self, reason: str) -> None:
        """Hook: the copy became passive (``reason``) or active again (``""``)."""

    def acting_passive(self) -> bool:
        """Call right before acting outside the graph. True: do not act.

        Asks ``passive_probe`` first when the copy is not already passive.
        """
        if not self._passive and self.passive_probe is not None:
            try:
                reason = str(self.passive_probe() or "")
            except Exception:  # noqa: BLE001 - no answer is not owned (runner.md)
                reason = ""
            if reason:
                self.set_passive(reason)
        return bool(self._passive)
