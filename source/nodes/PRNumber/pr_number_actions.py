"""PRNumber: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import NodeAction, PinSpec

SUMMARY = "Shows the pull-request number from the latest webhook packet it receives."

PINS: tuple[PinSpec, ...] = (
    PinSpec("json", "json", "in", required=True, description="Pull-request packets from a Webhook node."),
)

ACTIONS: tuple[NodeAction, ...] = ()
