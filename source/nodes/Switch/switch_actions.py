"""Switch: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import NodeAction, PinSpec

SUMMARY = "Routes each incoming task to one of two factories, whichever output is live."

PINS: tuple[PinSpec, ...] = (
    PinSpec("task", "task", "in", required=True, description="Tasks arrive here from a work stage."),
    PinSpec("upper", "task", "out", required=False, description="The factory used while the route is upper."),
    PinSpec("lower", "task", "out", required=False, description="The factory used while the route is lower."),
)

ACTIONS: tuple[NodeAction, ...] = (
    NodeAction(
        name="TOGGLE",
        fn="switch_app.toggle",
        summary="Flip which output carries the next task. Orders already sent are not replayed.",
        returns="nothing; the ROUTE parameter reads upper or lower.",
    ),
)
