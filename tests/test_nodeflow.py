"""The node-to-node workflow: WorkDispatcher → CloudFactory → PRManager.

Each test crosses a seam that unit tests on either side cannot reach — a Redis
stream, a GitHub issue list, or a GUI callback. The chain is cut at the Cursor
VM: CloudFactory tests live in ``test_cloudfactory_flow.py``. Here the GUI, the
stream contracts, and ``FakeGh`` stay real.

PRManager does not read Redis. It takes the same Git cable WorkDispatcher
uses and lists open PRs GitHub marks mergeable.

Scenario numbers match the table in `Docs/integration_testing.md`.
"""

from __future__ import annotations

import pytest
from conftest import WORK_CONTRACT_FIELDS, attach_factory, attach_git, signal_poll

pytestmark = [pytest.mark.canvas, pytest.mark.redis]

REPO_URL = "https://github.com/acme/widgets"
PR_URL = "https://github.com/acme/widgets/pull/1"


def connect_dispatcher(harness, url: str = REPO_URL, *, factory=False):
    """Drop WorkDispatcher and cable a Git node at a repo, as an operator would."""
    dispatcher = harness.drop("work_dispatcher")
    attach_git(harness, dispatcher, url)
    if factory:
        attach_factory(harness, dispatcher)
    signal_poll(dispatcher)
    return dispatcher


def connect_manager(harness, url: str = REPO_URL):
    """Drop PRManager, cable Git, and send one poll, as an operator would."""
    manager = harness.drop("pr_manager")
    attach_git(harness, manager, url)
    signal_poll(manager)
    return manager


def dispatch(
    harness,
    dispatcher,
    issue_id: int,
    *,
    model: str | None = None,
) -> None:
    """Wait for the issue row to appear, optionally pick a model, then press it."""
    harness.wait_for_widget(dispatcher, f"ticket_btn_{issue_id}")
    if model is not None:
        dispatcher.select(f"ticket_model_{issue_id}", model)
    dispatcher.click(f"ticket_btn_{issue_id}")


def test_t1_dispatch_writes_the_work_contract(
    fake_gh, harness, workorders
) -> None:
    """Catches a dispatch that never reached a WORK hash."""
    fake_gh.add_issue(41, "add-widget-tests", "Cover the widget module with tests.")

    dispatcher = connect_dispatcher(harness, factory=True)
    dispatch(harness, dispatcher, 41)

    entries = workorders()
    assert len(entries) == 1, f"expected one WORK hash, got {entries}"
    _order_id, fields = entries[0]

    assert WORK_CONTRACT_FIELDS <= set(fields), (
        "WORK hash must carry the contract names; "
        f"got {sorted(fields)}"
    )
    assert fields["repo_url"] == REPO_URL
    assert fields["auto_pr"] == "true"
    assert fields["title"] == "add-widget-tests"
    assert fields["instructions"] == "Cover the widget module with tests."
    assert fields["model"] == "grok-4.7"
    assert fields["issue"] == "41"
    # Nothing is written to the issue. The WORK hash is the claim.
    issued = next(item for item in fake_gh.issues if item.number == 41)
    assert issued.labels == ("agent-ready",)
    assert all(method == "GET" for method, _path, _query, _body in fake_gh.calls)


def test_t1d_issue_pictures_travel_on_the_work_hash(
    fake_gh, harness, workorders
) -> None:
    from samdesk_contracts.wire.work import cloud_order_from_work

    shot = "https://github.com/user-attachments/assets/demo-shot"
    fake_gh.add_issue(
        41,
        "match-the-mock",
        f"Build this. ![mock]({shot})",
    )

    dispatcher = connect_dispatcher(harness, factory=True)
    dispatch(harness, dispatcher, 41)

    entries = workorders()
    assert len(entries) == 1
    parsed = cloud_order_from_work(entries[0][1])
    assert parsed["pictures"] == [shot]


def test_t1b_issue_without_a_body_falls_back_to_its_title(
    fake_gh, harness, workorders
) -> None:
    fake_gh.add_issue(7, "bodyless-ticket", "")

    dispatcher = connect_dispatcher(harness, factory=True)
    dispatch(harness, dispatcher, 7)

    _order_id, fields = workorders()[0]
    assert fields["instructions"] == "bodyless-ticket"


def test_t2_per_row_model_combo_reaches_the_payload(
    fake_gh, harness, workorders
) -> None:
    """Catches per-row widget → payload wiring."""
    fake_gh.add_issue(42, "pick-a-model", "Use the fast model.")

    dispatcher = connect_dispatcher(harness, factory=True)
    dispatch(harness, dispatcher, 42, model="high")

    _order_id, fields = workorders()[0]
    assert fields["model"] == "claude-opus-5-5"
    assert fields["issue"] == "42"


def test_t1u_no_work_sink_does_not_dispatch(fake_gh, harness, workorders) -> None:
    fake_gh.add_issue(41, "add-widget-tests", "Cover the widget module with tests.")

    dispatcher = connect_dispatcher(harness)
    dispatch(harness, dispatcher, 41)

    assert workorders() == []
    assert dispatcher.exists("ticket_btn_41")
    harness.wait_until(
        lambda: "no WORK sink" in dispatcher.get("status_text"),
        message="an unrouted dispatch to say so",
    )


def test_t2b_github_failure_surfaces_in_the_status_widget(fake_gh, harness) -> None:
    fake_gh.repo_error = "could not resolve to a Repository"

    dispatcher = connect_dispatcher(harness)

    harness.wait_until(
        lambda: fake_gh.repo_error in dispatcher.get("status_text"),
        message="the GitHub error to reach the status widget",
    )
    assert not dispatcher.exists("ticket_btn_1")


def test_pr_manager_stays_idle_until_poll_input(fake_gh, harness) -> None:
    """Cabling git does not fetch. A poll input does."""
    fake_gh.add_merge_success(4, "t4-ticket", "https://github.com/acme/widgets/pull/4")
    manager = harness.drop("pr_manager")
    attach_git(harness, manager, REPO_URL)
    harness.pump(4)

    assert manager.get("status_text") == "Idle"
    assert manager.suffixes(r"^name::") == []
    assert manager.exists("poll.in")

    signal_poll(manager)
    harness.wait_for_widget(manager, "name::4")


def test_t4_mergeable_pr_populates_a_pr_row(fake_gh, harness) -> None:
    """Catches GitHub list → GUI population, which depends on the frame-pump drain."""
    pr_url = "https://github.com/acme/widgets/pull/4"
    fake_gh.add_merge_success(4, "t4-ticket", pr_url)
    manager = connect_manager(harness)

    harness.wait_for_widget(manager, "name::4")
    label = manager.label("name::4")
    assert "t4-ticket" in label
    assert "pull/4" in manager.get("name::4::tip_text")
    assert manager.exists("open_pr::4")
    assert manager.enabled("open_pr::4")
    assert manager.exists("pull::4")
    assert manager.enabled("pull::4")
    assert manager.exists("vscode::4")
    assert manager.enabled("vscode::4")
    assert manager.exists("cursor::4")
    assert manager.enabled("cursor::4")
    assert manager.shown("dismiss::4")


def test_t4b_agent_ready_issue_is_not_shown(fake_gh, harness) -> None:
    """PRManager must not render WorkDispatcher's agent-ready queue."""
    fake_gh.add_issue(4, "agent-only", "Cover the widget module.")
    manager = connect_manager(harness)

    harness.wait_until(
        lambda: "mergeable" in manager.get("status_text"),
        message="PRManager to connect and list mergeable PRs",
    )
    assert manager.suffixes(r"^name::") == []


def test_t5_a_pr_without_a_mergeable_status_is_not_listed(fake_gh, harness) -> None:
    """GitHub has to have scored it; an open PR with unknown mergeability is not enough."""
    fake_gh.add_pull_request(5, title="t5-ticket")
    fake_gh.add_merge_fail(6, "stuck", "https://github.com/acme/widgets/pull/6")
    manager = connect_manager(harness)

    harness.wait_until(
        lambda: "mergeable" in manager.get("status_text"),
        message="PRManager to connect and list mergeable PRs",
    )
    assert manager.suffixes(r"^name::") == []


def test_t5c_a_native_mergeable_pr_without_a_check_is_listed(
    fake_gh, harness
) -> None:
    """An open PR GitHub marks mergeable is listed."""
    pr_url = "https://github.com/acme/widgets/pull/176"
    fake_gh.add_pull_request(
        176, title="Create a file called faq.txt", url=pr_url, mergeable=True
    )
    manager = connect_manager(harness)

    harness.wait_for_widget(manager, "name::176")
    label = manager.label("name::176")
    assert "faq.txt" in label
    assert manager.enabled("open_pr::176")


def test_switching_repos_clears_pull_requests_before_the_next_poll(
    fake_gh, harness
) -> None:
    """The old repo's rows leave when the cable moves, and a late poll cannot restore them."""
    from pr_manager_app import MergeIssue, _LIVE

    fake_gh.add_merge_success(4, "t4-ticket", "https://github.com/acme/widgets/pull/4")
    manager = harness.drop("pr_manager")
    git = attach_git(harness, manager, REPO_URL)
    signal_poll(manager)
    harness.wait_for_widget(manager, "name::4")

    other = "https://github.com/acme/other"
    git.type_into("git_url", other)
    inst = _LIVE[manager.tag_prefix]
    inst._ui_queue.put(
        (
            "sync",
            [MergeIssue(4, "t4-ticket", "https://github.com/acme/widgets/pull/4")],
            [],
            REPO_URL,
        )
    )
    harness.pump(3)

    assert inst._current_repo_url == other
    assert not manager.exists("name::4")
    assert manager.get("status_text") == "Idle"


def test_t7_dismiss_hides_the_row(fake_gh, harness) -> None:
    """Dismiss is local: the PR stays open, the row stays gone while it is mergeable."""
    fake_gh.add_merge_success(7, "t7-ticket", "https://github.com/acme/widgets/pull/7")
    manager = connect_manager(harness)
    harness.wait_for_widget(manager, "name::7")
    assert manager.shown("dismiss::7")

    manager.click("dismiss::7")
    harness.pump(4)

    assert fake_gh.issue_closes == 0, "dismiss must not close GitHub issues"
    assert not manager.exists("name::7"), "the row widget outlived its dismiss"
    assert not manager.exists("open_pr::7")
    assert not manager.exists("pull::7")
    assert not manager.exists("vscode::7")
    assert not manager.exists("cursor::7")


def test_t7b_an_unscored_poll_does_not_bring_back_a_dismissed_row(
    fake_gh, harness
) -> None:
    """Dismiss sticks across the window where GitHub nulls ``mergeable``."""
    from pr_manager_app import _LIVE

    fake_gh.add_merge_success(7, "t7-ticket", "https://github.com/acme/widgets/pull/7")
    manager = connect_manager(harness)
    harness.wait_for_widget(manager, "name::7")
    manager.click("dismiss::7")
    harness.pump(4)
    assert not manager.exists("name::7")

    pr = next(item for item in fake_gh.pull_requests if item.number == 7)
    pr.mergeable = None
    inst = _LIVE[manager.tag_prefix]
    ok, issues, err, unscored = inst._fetch_merge_success("acme", "widgets")
    assert ok and err is None
    assert issues == []
    assert unscored == [7]
    inst._sync_rows(issues, unscored)
    assert 7 in inst._dismissed

    pr.mergeable = True
    ok, issues, err, unscored = inst._fetch_merge_success("acme", "widgets")
    assert ok and err is None and unscored == []
    assert [issue.id for issue in issues] == [7]
    inst._sync_rows(issues, unscored)
    harness.pump(2)
    assert not manager.exists("name::7"), "a dismissed PR returned after GitHub scored it"
    assert 7 in inst._dismissed


def test_t7c_merge_closes_exactly_one_issue(fake_gh) -> None:
    """Merging into dev closes the linked issue. Dismiss does not.

    GitHub only honors ``Closes #N`` on the default branch. The lifecycle
    helper is what actually closes the ticket, and only the one the body names.
    """
    from samdesk_contracts.human_gate import apply_pull_lifecycle

    fake_gh.add_issue(41, "landed")
    fake_gh.add_issue(42, "still-open")
    body = (
        "Shipped.\n\nCloses #41\n"
        "See https://github.com/acme/widgets/issues/42 and https://example.com/a#42\n"
    )
    closed = apply_pull_lifecycle("acme", "widgets", body, merged=True, api=fake_gh)
    assert closed == 1
    assert fake_gh.issue_closes == 1
    landed = next(item for item in fake_gh.issues if item.number == 41)
    other = next(item for item in fake_gh.issues if item.number == 42)
    assert landed.state == "closed"
    assert landed.state_reason == "completed"
    assert other.state == "open"


def test_t8_full_chain_from_dispatch_to_mergeable_pr(
    fake_gh, harness, workorders
) -> None:
    """Dispatch WORK, and a mergeable PR row, with both FEs hosted.

    The only scenario where two FEs share pump state, which is the exact
    condition under which the frame-pump blockers manifest. PRManager reads
    GitHub, not CLOUDFINISHED, so the two sides of the board are independent
    inputs on one pump.
    """
    fake_gh.add_issue(88, "t8-ticket", "Do the thing.")
    fake_gh.add_merge_success(12, "t8-pr", "https://github.com/acme/widgets/pull/12")

    dispatcher = connect_dispatcher(harness, factory=True)
    manager = connect_manager(harness)

    dispatch(harness, dispatcher, 88)
    assert len(workorders()) == 1

    harness.wait_for_widget(manager, "name::12")
    signal_poll(dispatcher)

    harness.wait_until(
        lambda: "agent-ready" in dispatcher.get("status_text"),
        message="WorkDispatcher to keep draining alongside PRManager",
    )
    assert not dispatcher.exists("ticket_btn_88")

    label = manager.label("name::12")
    assert "t8-pr" in label
    assert manager.enabled("open_pr::12")
    assert manager.enabled("pull::12")
    assert manager.enabled("vscode::12")
    assert manager.enabled("cursor::12")
    assert manager.shown("dismiss::12")
    harness.screenshot("t8-merge-success-pr")


def _route_pulls(monkeypatch, origin) -> None:
    """Keep the GitHub URL in the GUI; clone from the local origin."""
    import pr_manager_app

    original = pr_manager_app.pull_pr

    def routed(*, url: str, repo: str, pr_number: int, root=None):
        return original(
            url=str(origin),
            repo=repo,
            pr_number=pr_number,
            root=root,
        )

    monkeypatch.setattr(pr_manager_app, "pull_pr", routed)


def test_t9_pull_clones_the_pr_into_scope(
    fake_gh, harness, monkeypatch, pr_scope_root, tmp_path
) -> None:
    """Catches the pull button wiring to a gitignored Scope checkout."""
    from test_pr_manager_scope import local_origin, publish_pull_ref

    origin, work = local_origin(tmp_path / "origin-root")
    publish_pull_ref(origin, work, 4)
    fake_gh.add_merge_success(4, "t9-ticket", "https://github.com/acme/widgets/pull/4")
    _route_pulls(monkeypatch, origin)

    manager = connect_manager(harness)
    harness.wait_for_widget(manager, "pull::4")
    assert manager.enabled("vscode::4")
    assert manager.enabled("cursor::4")

    manager.click("pull::4")
    dest = pr_scope_root / "widgets" / "pr-4"
    harness.wait_until(
        lambda: (dest / "pr.txt").is_file(),
        message="PR checkout to land under PR_SCOPE_ROOT",
    )
    assert (dest / ".git").exists()
    assert (dest / "pr.txt").read_text(encoding="utf-8") == "changes from pr 4\n"
    harness.wait_until(
        lambda: "Pulled pr-4" in manager.get("status_text"),
        message="status to report the scoped checkout",
    )
    harness.screenshot("t9-pulled-pr")


def test_t9b_a_second_pull_resets_the_same_checkout(
    fake_gh, harness, monkeypatch, pr_scope_root, tmp_path
) -> None:
    """A later PR head must replace the files already in Scope."""
    from test_pr_manager_scope import local_origin, publish_pull_ref

    origin, work = local_origin(tmp_path / "origin-root")
    publish_pull_ref(origin, work, 4, text="first\n")
    fake_gh.add_merge_success(4, "t9b-ticket", "https://github.com/acme/widgets/pull/4")
    _route_pulls(monkeypatch, origin)

    manager = connect_manager(harness)
    harness.wait_for_widget(manager, "pull::4")
    manager.click("pull::4")
    dest = pr_scope_root / "widgets" / "pr-4"
    harness.wait_until(
        lambda: (dest / "pr.txt").is_file()
        and (dest / "pr.txt").read_text(encoding="utf-8") == "first\n",
        message="first PR head to land in Scope",
    )

    publish_pull_ref(origin, work, 4, text="second\n")

    manager.click("pull::4")
    harness.wait_until(
        lambda: (dest / "pr.txt").read_text(encoding="utf-8") == "second\n",
        message="second pull to hard-reset onto the new PR head",
    )
