"""Webhook: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import NodeAction, PinSpec

SUMMARY = "Delivers each signed GitHub pull-request webhook packet to the nodes cabled to it."

PINS: tuple[PinSpec, ...] = (
    PinSpec("json", "json", "out", required=False, description="One packet per pull_request delivery."),
)

ACTIONS: tuple[NodeAction, ...] = ()
