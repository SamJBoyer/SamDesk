"""VisionBoard: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import NodeAction, PinSpec

SUMMARY = "A sticky-note board for laying out ideas; it connects to nothing."

PINS: tuple[PinSpec, ...] = ()

ACTIONS: tuple[NodeAction, ...] = ()
