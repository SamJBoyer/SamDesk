"""GhAccessNode: its public calls, pins, and one-line summary, declared as data.

The actions here are exactly the calls ``API.md`` documents
(``tests/test_action_parity.py`` holds the two together). Adding a call is an
API change: document it in ``API.md`` first. See ``source/contracts/actions.md``.
"""

from __future__ import annotations

from samdesk_contracts.actions import ActionParam, NodeAction, PinSpec

SUMMARY = "Holds one GitHub repo URL, checks it is reachable, lists its branches, and broadcasts the URL and the selected branch."

PINS: tuple[PinSpec, ...] = (
    PinSpec("repo", "repo", "out", required=False, description="The repo URL."),
    PinSpec("target", "target", "out", required=False, description="The selected branch."),
)

ACTIONS: tuple[NodeAction, ...] = (
    NodeAction(
        name="set_gh_url",
        fn="gh_access_app.set_gh_url",
        summary="Write the GitHub repo URL and broadcast it on the repo pin. A blank URL clears it. The lamp then checks the repo and refreshes the branch list.",
        params=(
            ActionParam("url", "str", "https://github.com/owner/repo or git@github.com:owner/repo."),
        ),
        returns="nothing; use get_remote_status for the check.",
    ),
    NodeAction(
        name="get_remote_status",
        fn="gh_access_app.get_remote_status",
        summary="The connection lamp as a word.",
        returns="idle, checking, reachable, or unreachable. Idle is a blank URL and the lamp is red. A rate limit is unreachable; the canvas log names it.",
        read_only=True,
    ),
)
