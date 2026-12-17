"""IssueSelector: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import ActionParam, NodeAction, PinSpec

SUMMARY = "Lists open GitHub issues carrying a label and sends the chosen one on the live output."

PINS: tuple[PinSpec, ...] = (
    PinSpec("when", "when", "in", required=False, description="A pulse here calls POLL_REMOTE."),
    PinSpec("repo", "repo", "in", required=True, description="The repo this board reads."),
    PinSpec(
        "target",
        "target",
        "in",
        required=False,
        description="Branch a WORK_ORDER acts on. Absent or blank, the order leaves ref empty and the factory chooses the base branch.",
    ),
    PinSpec(
        "work_order",
        "work_order",
        "out",
        required=False,
        description="Live in WORK_ORDER mode. Task Stage receives the order.",
    ),
    PinSpec(
        "command",
        "command",
        "out",
        required=False,
        description="Live in COMMAND mode. The issue title and body.",
        live=False,
    ),
    PinSpec(
        "target",
        "target",
        "out",
        required=False,
        description="Live in TARGET mode. The issue reference, #N.",
        live=False,
    ),
    PinSpec(
        "when",
        "when",
        "out",
        required=False,
        description="Fires once after a ticket press sends on the live output. A press that does not send does not fire.",
    ),
)

ACTIONS: tuple[NodeAction, ...] = (
    NodeAction(
        name="LIST_TICKETS",
        fn="issue_selector_app.list_tickets",
        summary="Tickets on the board. Call this for ids to pass to SEND_TICKETS.",
        returns="[{id, title, url, failed, reason}]; failed is '1' when the newest order errored.",
        read_only=True,
    ),
    NodeAction(
        name="SEND_TICKETS",
        fn="issue_selector_app.send_tickets",
        summary="Act on one ticket the way the row button does for the live output, then fire WHEN. A press that does not send does not fire.",
        params=(
            ActionParam("ticket_id", "str", "An id from LIST_TICKETS, as the string it returned."),
        ),
        returns="bool: false when the id is absent or the dispatch did not land.",
        external=True,
    ),
    NodeAction(
        name="CHANGE_TARGET_LABEL",
        fn="issue_selector_app.change_target_label",
        summary="Track another issue label. Clears the board; the next POLL_REMOTE fetches that queue.",
        params=(
            ActionParam("label", "str", "The GitHub issue label to list. Blank means agent-ready."),
        ),
        returns="bool",
    ),
    NodeAction(
        name="POLL_REMOTE",
        fn="issue_selector_app.poll_remote",
        summary="Fetch the labeled issues from GitHub once, on a worker; the board fills a moment later.",
        returns="nothing; use wait or LIST_TICKETS to see the result.",
    ),
)
