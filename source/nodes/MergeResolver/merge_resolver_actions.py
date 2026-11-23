"""MergeResolver: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import ActionParam, NodeAction, PinSpec

SUMMARY = "Lists pull requests that no longer merge and dispatches a work order to fix the chosen one on its own branch."

PINS: tuple[PinSpec, ...] = (
    PinSpec("when", "when", "in", required=False, description="A pulse here calls POLL_REMOTE."),
    PinSpec("repo", "repo", "in", required=True, description="The repo this board reads."),
    PinSpec(
        "target",
        "target",
        "in",
        required=False,
        description="Branch the board reads. #N or an issue URL is ignored. Open means every base.",
    ),
    PinSpec("work_order", "work_order", "out", required=True, description="Task Stage receives the work order."),
)

ACTIONS: tuple[NodeAction, ...] = (
    NodeAction(
        name="LIST_TICKETS",
        fn="merge_resolver_app.list_tickets",
        summary="Conflicting pulls on the board. Call this for ids to pass to SEND_TICKET.",
        returns="[{id, title, url, branch, base, fixing}]; fixing is '1' while a fix is in hand.",
        read_only=True,
    ),
    NodeAction(
        name="SEND_TICKET",
        fn="merge_resolver_app.send_ticket",
        summary="Send one conflicting pull to be fixed on its own branch, as the row button does. Downstream, a factory launches a coding agent for it.",
        params=(
            ActionParam("ticket_id", "str", "An id from LIST_TICKETS, as the string it returned."),
        ),
        returns="bool: false when the id is absent, already fixing, or the dispatch did not land.",
        external=True,
    ),
    NodeAction(
        name="POLL_REMOTE",
        fn="merge_resolver_app.poll_remote",
        summary="Fetch conflicting pulls on the TARGET branch, or on every base when that cable is open or not a branch; the board fills a moment later.",
        returns="nothing; use wait or LIST_TICKETS to see the result.",
    ),
)
