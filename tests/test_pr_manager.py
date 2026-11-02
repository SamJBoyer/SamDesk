"""PR Manager lists pulls GitHub marks mergeable and can close one.

No live GitHub call and no browser. ``FakeGh`` stands in for the REST client.
Cabling GIT does not fetch. A poll input does. REJECT queues a close.
"""

from __future__ import annotations

import pytest
from conftest import attach_git

pytestmark = pytest.mark.canvas

REPO_URL = "https://github.com/acme/widgets"
READY_URL = "https://github.com/acme/widgets/pull/4"


def test_pr_manager_lists_mergeable_pulls_and_reject_closes(fake_gh, harness) -> None:
    """Idle until a poll. Only mergeable pulls. Reject closes; it does not merge."""
    from pr_manager_app import list_tickets, poll_remote

    fake_gh.add_merge_success(4, "t4-ticket", READY_URL)
    fake_gh.add_merge_fail(6, "stuck", "https://github.com/acme/widgets/pull/6")
    fake_gh.add_pull_request(5, title="unscored", mergeable=None)

    manager = harness.drop("pr_manager")
    attach_git(harness, manager, REPO_URL)
    harness.pump(4)

    assert manager.get("status_text") == "Idle"
    assert manager.suffixes(r"^name::") == []
    assert manager.exists("poll.in")
    assert fake_gh.pr_lists == 0
    assert fake_gh.pr_views == 0

    poll_remote(manager.tag_prefix)
    harness.wait_for_widget(manager, "name::4")

    assert "t4-ticket" in manager.label("name::4")
    assert manager.suffixes(r"^name::\d+$") == ["name::4"]
    listed = list_tickets(manager.tag_prefix)
    assert [row["id"] for row in listed] == ["4"]
    assert listed[0]["title"] == "t4-ticket"
    assert listed[0]["pr_url"] == READY_URL

    assert manager.click("reject::4") is True
    harness.wait_until(
        lambda: fake_gh.pr_closes == 1,
        message="REJECT to close the pull",
    )
    writes = [
        (method, path, body)
        for method, path, _query, body in fake_gh.calls
        if method != "GET"
    ]
    assert writes == [("PATCH", "/repos/acme/widgets/pulls/4", {"state": "closed"})]
    assert not any("/merge" in path for _method, path, _query, _body in fake_gh.calls)
    harness.wait_until(
        lambda: not manager.exists("name::4"),
        message="the closed pull to leave the board",
    )
    assert list_tickets(manager.tag_prefix) == []
