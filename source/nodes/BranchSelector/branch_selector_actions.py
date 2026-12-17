"""BranchSelector: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import ActionParam, NodeAction, PinSpec

SUMMARY = "Lists the repo's branches, filtered by open pull requests, and broadcasts the chosen branch."

PINS: tuple[PinSpec, ...] = (
    PinSpec("repo", "repo", "in", required=True, description="The repo this board reads."),
    PinSpec("when", "when", "in", required=False, description="A pulse here calls POLL_REMOTE."),
    PinSpec("target", "target", "out", required=False, description="The highlighted or sent branch name. Set when the highlight changes, with no WHEN."),
    PinSpec(
        "when",
        "when",
        "out",
        required=False,
        description="Fires once after the branch is broadcast.",
    ),
)

ACTIONS: tuple[NodeAction, ...] = (
    NodeAction(
        name="SET_PR_BOX",
        fn="branch_selector_app.set_pr_box",
        summary="Show only branches with an open pull request. Green and Red stay disabled while this is off.",
        params=(
            ActionParam("value", "bool", "True checks the box. False clears it and disables Green and Red."),
        ),
        returns="bool: false when that tag is not hosted.",
    ),
    NodeAction(
        name="SET_GREEN_BOX",
        fn="branch_selector_app.set_green_box",
        summary="With PR on, keep pulls GitHub can merge. Refused while PR is off.",
        params=(
            ActionParam("value", "bool", "True checks the box. False clears it."),
        ),
        returns="bool: false when that tag is not hosted or PR is off.",
    ),
    NodeAction(
        name="SET_RED_BOX",
        fn="branch_selector_app.set_red_box",
        summary="With PR on, keep pulls GitHub marks conflicting. Refused while PR is off.",
        params=(
            ActionParam("value", "bool", "True checks the box. False clears it."),
        ),
        returns="bool: false when that tag is not hosted or PR is off.",
    ),
    NodeAction(
        name="LIST_TICKETS",
        fn="branch_selector_app.list_tickets",
        summary="Branches on the board. id is the branch name; pass it to SEND_TICKETS.",
        returns="[{id, branch, pr, mergeable}]",
        read_only=True,
    ),
    NodeAction(
        name="SEND_TICKETS",
        fn="branch_selector_app.send_tickets",
        summary="Highlight that branch, broadcast it on TARGET, then fire WHEN once. Same path as the row button.",
        params=(
            ActionParam("ticket_id", "str", "A branch name from LIST_TICKETS."),
        ),
        returns="bool: false when that branch is not on the board.",
        external=True,
    ),
    NodeAction(
        name="HIGHLIGHT_TICKET",
        fn="branch_selector_app.highlight_ticket",
        summary="Highlight that branch and put it on TARGET. WHEN does not fire, so nothing is sent.",
        params=(
            ActionParam("ticket_id", "str", "A branch name from LIST_TICKETS."),
        ),
        returns="bool: false when that branch is not on the board.",
    ),
    NodeAction(
        name="POLL_REMOTE",
        fn="branch_selector_app.poll_remote",
        summary="Fetch branches and open pull requests once. The WHEN input calls this.",
        returns="nothing; use wait or LIST_TICKETS to see the result.",
    ),
)
