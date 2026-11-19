"""TestDispatcher: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import ActionParam, NodeAction, PinSpec

SUMMARY = "Lists open pull requests and dispatches a work order that runs the selected local skill against the chosen one."

PINS: tuple[PinSpec, ...] = (
    PinSpec("when", "when", "in", required=False, description="A pulse here calls POLL_REMOTE."),
    PinSpec("repo", "repo", "in", required=True, description="The repo this board reads."),
    PinSpec("work_order", "work_order", "out", required=True, description="The work stage that receives the work order."),
)

ACTIONS: tuple[NodeAction, ...] = (
    NodeAction(
        name="LIST_TICKETS",
        fn="test_dispatcher_app.list_tickets",
        summary="Open pull requests on the board. Call this for ids to pass to SEND_TICKET.",
        returns="[{id, title, url, branch, base}]",
        read_only=True,
    ),
    NodeAction(
        name="SEND_TICKET",
        fn="test_dispatcher_app.send_ticket",
        summary="Dispatch the selected skill against one pull, as the row button does. Downstream, a factory launches a coding agent for it.",
        params=(
            ActionParam("ticket_id", "str", "An id from LIST_TICKETS, as the string it returned."),
        ),
        returns="bool: false when the id is absent, the pull has no branch, no skill is selected, or the dispatch did not land.",
        external=True,
    ),
    NodeAction(
        name="SELECT_SKILL",
        fn="test_dispatcher_app.select_skill",
        summary="Point the skill combo at a skill directory under this repo's .cursor/skills.",
        params=(
            ActionParam("name", "str", "Directory name under .cursor/skills that contains SKILL.md."),
        ),
        returns="bool: false when that skill is not on disk.",
    ),
    NodeAction(
        name="POLL_REMOTE",
        fn="test_dispatcher_app.poll_remote",
        summary="Fetch the open pull requests from GitHub once and refresh the skill list; the board fills a moment later.",
        returns="nothing; use wait or LIST_TICKETS to see the result.",
    ),
)
