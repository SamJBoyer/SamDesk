"""IssueBuilder: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import NodeAction, PinSpec

SUMMARY = "Turns the text typed on its face into a GitHub issue on the cabled repo, written up by the selected model."

PINS: tuple[PinSpec, ...] = (
    PinSpec("repo", "repo", "in", required=True, description="The repo the issue is opened on."),
)

ACTIONS: tuple[NodeAction, ...] = (
    NodeAction(
        name="FILE_ISSUE",
        fn="issue_builder_app.file_issue",
        summary="Send the chat text to the selected model to write it up, then open that issue on the cabled GitHub repo. Uses model credit and writes to GitHub.",
        returns="nothing; the status light blinks while filing and stays lit when the issue is open.",
        external=True,
    ),
)
