"""Pulse: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import NodeAction, PinSpec

SUMMARY = "Fires a trigger by hand or on a timer; each pulse calls the nodes cabled to its output."

PINS: tuple[PinSpec, ...] = (
    PinSpec("when", "when", "in", required=False, description="A pulse here fires this node."),
    PinSpec("when", "when", "out", required=False, description="Fires the action bound on each cabled node."),
)

ACTIONS: tuple[NodeAction, ...] = (
    NodeAction(
        name="PULSE",
        fn="pulse_app.pulse",
        summary="Fire one pulse now: every node cabled to the output runs its trigger action (a poll, a stamp, another pulse).",
        returns="nothing",
        external=True,
    ),
)
