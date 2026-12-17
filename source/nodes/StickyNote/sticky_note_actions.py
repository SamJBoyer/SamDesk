"""Sticky Note: its one-line summary, declared as data.

There is no public call and no pin. The square is the interface. ``API.md``
says so, and ``tests/test_action_parity.py`` holds the two together. See
``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import NodeAction, PinSpec

SUMMARY = "Holds a note on the graph, in a yellow square."

PINS: tuple[PinSpec, ...] = ()

ACTIONS: tuple[NodeAction, ...] = ()
