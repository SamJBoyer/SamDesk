"""TestDispatcher flow: GitHub failure paths, skill-file refusals, and the poll wake.

``tests/test_test_dispatcher.py`` covers the happy path. These cover what goes
wrong around it:

- a repo or pull-request read that fails shows a failure status and no rows;
- a skill that is missing, deleted, unreadable, or empty never dispatches;
- ``poll_remote`` wakes one fetch (and rescans the skills);
- no test reads this worktree's ``.cursor/skills``: the autouse ``isolated``
  fixture points ``skills_root`` at ``tmp_path``.

GitHub is the ``fake_gh`` fixture, so ``check_repo`` and ``list_open_prs`` run
for real against canned answers. Tests that touch Dear PyGui widgets are
``canvas`` and build their own context (no viewport).
"""

from __future__ import annotations

import queue
import time
from pathlib import Path

import pytest
from samdesk_contracts.chrome import MUTED, STATUS_FAIL, STATUS_OK

REPO = "https://github.com/acme/widgets"
SKILL = "Act on the open pull.\nKeep the branch's own changes.\n"
STATUS_TAG = "primary::status_text"
# The unpatched ``skills_root``, captured before the first fence goes up.
_REAL: dict[str, object] = {}


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Fence the node off from Redis and from the real ``.cursor/skills``."""
    import test_dispatcher_app as app

    root = tmp_path / "skills"
    _REAL.setdefault("skills_root", app.skills_root)
    monkeypatch.setattr(app, "skills_root", lambda: root)
    monkeypatch.setattr(app.TestDispatcher, "_connect_redis", lambda self: None)
    return root


@pytest.fixture
def dpg_context():
    import dearpygui.dearpygui as dpg

    dpg.create_context()
    try:
        with dpg.window():
            dpg.add_text("", tag=STATUS_TAG)
        yield dpg
    finally:
        dpg.destroy_context()


def _write_skill(root: Path, name: str, text: str = SKILL) -> Path:
    path = root / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _node(url: str = REPO):
    import test_dispatcher_app as app

    node = app.TestDispatcher()
    node._current_repo_url = url
    return node


def _messages(node) -> list[tuple]:
    out: list[tuple] = []
    while True:
        try:
            out.append(node._ui_queue.get_nowait())
        except queue.Empty:
            return out


def _ticket(app, number: int = 12, branch: str = "feature"):
    return app.PullTicket(number, f"PR {number}", f"{REPO}/pull/{number}", branch, "dev")


# --- skills_root isolation ---------------------------------------------------


def test_skills_root_is_the_worktree_skills_folder(tmp_path: Path, monkeypatch) -> None:
    """The real helper is ``<worktree>/.cursor/skills``; the autouse fence replaced it."""
    import test_dispatcher_app as app

    monkeypatch.setattr(app, "resolve_worktree_root", lambda: tmp_path / "checkout")
    assert _REAL["skills_root"]() == tmp_path / "checkout" / ".cursor" / "skills"
    # The fence is in force for this test, so a node never sees that path.
    assert app.skills_root() == tmp_path / "skills"


def test_a_new_node_indexes_only_the_fenced_skills_root(isolated: Path, tmp_path: Path) -> None:
    import test_dispatcher_app as app

    _write_skill(isolated, "mine")
    node = _node()
    assert node._skills_root == isolated
    assert list(node._skill_paths) == ["mine"]
    assert node._skill == "mine"
    # Nothing came from the checkout this test file lives in.
    real = Path(app.__file__).resolve().parents[3] / ".cursor" / "skills"
    assert all(real not in path.parents for path in node._skill_paths.values())


def test_with_no_skills_directory_nothing_is_selected(isolated: Path) -> None:
    assert not isolated.exists()
    node = _node()
    assert node._skill_paths == {}
    assert node._skill == ""


# --- repo and pull-request error paths ---------------------------------------


def test_a_repo_that_cannot_be_read_reports_failure_and_lists_no_pulls(fake_gh) -> None:
    fake_gh.repo_error = "HTTP 404: Not Found"
    fake_gh.add_pull_request(7, head="topic", title="would be listed")
    node = _node()

    node._fetch_once()

    assert _messages(node) == [("status", "HTTP 404: Not Found", STATUS_FAIL, REPO)]
    assert fake_gh.pr_lists == 0, "the pull list was read after the repo check failed"
    assert node._rows == {}


def test_a_pull_list_that_fails_reports_failure_and_no_rows(fake_gh) -> None:
    fake_gh.issue_error = "HTTP 500: upstream broke"
    fake_gh.add_pull_request(7, head="topic")
    node = _node()

    node._fetch_once()

    messages = _messages(node)
    assert len(messages) == 1, messages
    kind, text, color, url = messages[0]
    assert (kind, color, url) == ("status", STATUS_FAIL, REPO)
    assert "HTTP 500" in text
    assert fake_gh.repo_views == 1 and fake_gh.pr_lists == 1
    assert node._rows == {}


@pytest.mark.parametrize(
    "check, listing, expected",
    [
        ((False, ""), None, "Connection failed"),
        ((False, "rate limited"), None, "rate limited"),
        ((True, ""), (False, [], ""), "Connection failed"),
        ((True, ""), (False, [], "HTTP 403: Rate limit exceeded"), "HTTP 403: Rate limit exceeded"),
    ],
)
def test_a_failed_read_always_has_a_message(monkeypatch, check, listing, expected) -> None:
    import test_dispatcher_app as app

    monkeypatch.setattr(app, "check_repo", lambda owner, repo, **_k: check)
    monkeypatch.setattr(
        app,
        "list_open_prs",
        lambda owner, repo, **_k: listing or pytest.fail("pulls listed after a failed check"),
    )
    node = _node()

    node._fetch_once()

    assert _messages(node) == [("status", expected, STATUS_FAIL, REPO)]


def test_no_cabled_repo_makes_no_github_call(fake_gh) -> None:
    node = _node(url="")

    node._fetch_once()

    assert _messages(node) == [("status", "No Git connection", MUTED, "")]
    assert fake_gh.calls == []


@pytest.mark.parametrize("url", ["http://github.com/acme/widgets", "not a url", "https://example.com/a/b"])
def test_an_unsupported_url_is_refused_before_github_is_called(fake_gh, url: str) -> None:
    node = _node(url=url)

    node._fetch_once()

    assert _messages(node) == [
        ("status", "Unsupported URL (GitHub https or SSH required)", STATUS_FAIL, url)
    ]
    assert fake_gh.calls == []


@pytest.mark.canvas
def test_a_failed_fetch_paints_the_failure_and_leaves_the_board_empty(
    dpg_context, fake_gh
) -> None:
    import test_dispatcher_app as app

    fake_gh.repo_error = "HTTP 404: Not Found"
    node = _node()
    app._LIVE["primary"] = node
    try:
        node._fetch_once()
        node._drain_ui_queue()

        assert dpg_context.get_value(STATUS_TAG) == "HTTP 404: Not Found"
        assert app.list_tickets("primary") == []
    finally:
        app._LIVE.pop("primary", None)


@pytest.mark.canvas
def test_a_result_for_a_repo_that_is_no_longer_cabled_is_discarded(dpg_context, fake_gh) -> None:
    fake_gh.add_pull_request(7, head="topic")
    node = _node()
    node._fetch_once()
    node._current_repo_url = "https://github.com/acme/elsewhere"
    dpg_context.set_value(STATUS_TAG, "Idle")

    node._drain_ui_queue()

    assert dpg_context.get_value(STATUS_TAG) == "Idle"
    assert node._rows == {}


# --- a skill that cannot be sent never dispatches ----------------------------


def _unreadable(path: Path) -> None:
    path.write_bytes(b"\xff\xfe\x00 not utf-8 \xc3\x28")


def _delete_dir(path: Path) -> None:
    import shutil

    shutil.rmtree(path.parent)


@pytest.mark.canvas
@pytest.mark.parametrize(
    "break_skill, status",
    [
        (lambda path: path.unlink(), "skill unreadable"),
        (_delete_dir, "skill unreadable"),
        (lambda path: path.write_text("", encoding="utf-8"), "skill is empty"),
        (lambda path: path.write_text(" \n\t\n", encoding="utf-8"), "skill is empty"),
        (_unreadable, "skill unreadable"),
    ],
    ids=["file-deleted", "directory-deleted", "empty", "whitespace", "not-utf8"],
)
def test_a_skill_gone_bad_after_indexing_refuses_to_dispatch(
    dpg_context, isolated: Path, monkeypatch, break_skill, status: str
) -> None:
    import test_dispatcher_app as app

    path = _write_skill(isolated, "setup-node")
    node = _node()
    assert node._skill == "setup-node"
    node._rows[12] = _ticket(app)
    sent: list[dict] = []
    monkeypatch.setattr(
        app, "dispatch_to_connected_sinks", lambda *_a, **kw: sent.append(kw) or ["order-1"]
    )
    break_skill(path)

    pressed = node.send_ticket("12")

    assert pressed is False
    assert sent == [], "a bad skill still published a work order"
    assert dpg_context.get_value(STATUS_TAG) == status
    assert 12 in node._rows, "the pull left the board though nothing was sent"


@pytest.mark.canvas
def test_no_skill_at_all_refuses_to_dispatch(dpg_context, monkeypatch) -> None:
    import test_dispatcher_app as app

    node = _node()
    assert node._skill == "" and node._skill_paths == {}
    node._rows[12] = _ticket(app)
    sent: list[object] = []
    monkeypatch.setattr(
        app, "dispatch_to_connected_sinks", lambda *_a, **_k: sent.append(1) or ["order-1"]
    )

    assert node.send_ticket(12) is False

    assert sent == []
    assert dpg_context.get_value(STATUS_TAG) == "no skill"
    assert 12 in node._rows


@pytest.mark.canvas
def test_a_selection_that_is_not_an_indexed_skill_refuses_to_dispatch(
    dpg_context, isolated: Path, monkeypatch
) -> None:
    import test_dispatcher_app as app

    _write_skill(isolated, "setup-node")
    node = _node()
    node._skill = "vanished"
    node._rows[12] = _ticket(app)
    sent: list[object] = []
    monkeypatch.setattr(
        app, "dispatch_to_connected_sinks", lambda *_a, **_k: sent.append(1) or ["order-1"]
    )

    assert node.send_ticket(12) is False

    assert sent == []
    assert dpg_context.get_value(STATUS_TAG) == "no skill"


@pytest.mark.canvas
def test_a_pull_with_no_branch_is_not_sent_even_with_a_good_skill(
    dpg_context, isolated: Path, monkeypatch
) -> None:
    import test_dispatcher_app as app

    _write_skill(isolated, "setup-node")
    node = _node()
    node._rows[3] = _ticket(app, 3, branch="")
    sent: list[object] = []
    monkeypatch.setattr(
        app, "dispatch_to_connected_sinks", lambda *_a, **_k: sent.append(1) or ["order-1"]
    )

    assert node.send_ticket(3) is False

    assert sent == []
    assert 3 in node._rows


@pytest.mark.canvas
def test_a_skill_deleted_from_disk_drops_out_on_the_next_poll(
    dpg_context, isolated: Path, fake_gh, monkeypatch
) -> None:
    import test_dispatcher_app as app

    monkeypatch.setattr("samdesk_ui.board.connected_gh_url", lambda _tag: REPO)
    keep = _write_skill(isolated, "alpha")
    gone = _write_skill(isolated, "beta")
    node = _node()
    node._skill = "beta"
    assert set(node._skill_paths) == {"alpha", "beta"}

    gone.unlink()
    gone.parent.rmdir()
    node.poll_remote()
    assert list(node._skill_paths) == ["alpha"]
    assert node._skill == "alpha"

    keep.unlink()
    keep.parent.rmdir()
    node.poll_remote()
    assert node._skill_paths == {}
    assert node._skill == ""


# --- poll_remote wakes a fetch -----------------------------------------------


def _next(node, timeout: float = 5.0) -> tuple:
    return node._ui_queue.get(timeout=timeout)


@pytest.mark.canvas
def test_poll_remote_wakes_one_fetch(dpg_context, fake_gh, monkeypatch) -> None:
    import test_dispatcher_app as app

    monkeypatch.setattr("samdesk_ui.board.connected_gh_url", lambda _tag: REPO)
    fake_gh.add_pull_request(7, head="topic", title="first", base="main")
    fake_gh.add_pull_request(8, head="other", title="second", base="main")
    node = _node(url="")
    node._start_services()
    try:
        # Nothing polls on a timer: a started node stays quiet until woken.
        time.sleep(0.2)
        assert node._ui_queue.empty()
        assert fake_gh.calls == []

        node.poll_remote()

        assert _next(node) == ("status", "Connected — 2 open PRs", STATUS_OK, REPO)
        kind, rows, url = _next(node)
        assert kind == "sync" and url == REPO
        assert sorted((row.id, row.branch, row.base) for row in rows) == [
            (7, "topic", "main"),
            (8, "other", "main"),
        ]
        assert fake_gh.repo_views == 1 and fake_gh.pr_lists == 1
        # One wake, one fetch.
        time.sleep(0.2)
        assert node._ui_queue.empty()
        assert fake_gh.pr_lists == 1
    finally:
        node.shutdown()
    assert node._poll_thread is None


@pytest.mark.canvas
def test_each_poll_remote_is_another_fetch(dpg_context, fake_gh, monkeypatch) -> None:
    import test_dispatcher_app as app

    monkeypatch.setattr("samdesk_ui.board.connected_gh_url", lambda _tag: REPO)
    fake_gh.add_pull_request(7, head="topic")
    node = _node(url="")
    node._start_services()
    try:
        node.poll_remote()
        assert _next(node)[1] == "Connected — 1 open PR"
        assert _next(node)[0] == "sync"

        fake_gh.add_pull_request(8, head="more")
        node.poll_remote()
        assert _next(node)[1] == "Connected — 2 open PRs"
        assert {row.id for row in _next(node)[1]} == {7, 8}
    finally:
        node.shutdown()
    assert fake_gh.pr_lists == 2


@pytest.mark.canvas
def test_poll_remote_with_no_cable_wakes_a_fetch_that_says_so(dpg_context, fake_gh, monkeypatch) -> None:
    import test_dispatcher_app as app

    monkeypatch.setattr("samdesk_ui.board.connected_gh_url", lambda _tag: None)
    node = _node(url="")
    node._start_services()
    try:
        node.poll_remote()
        assert _next(node) == ("status", "No Git connection", MUTED, "")
    finally:
        node.shutdown()
    assert fake_gh.calls == []


@pytest.mark.canvas
def test_poll_remote_failure_wakes_a_fetch_that_reports_it(dpg_context, fake_gh, monkeypatch) -> None:
    import test_dispatcher_app as app

    monkeypatch.setattr("samdesk_ui.board.connected_gh_url", lambda _tag: REPO)
    fake_gh.repo_error = "HTTP 401: Bad credentials"
    node = _node(url="")
    node._start_services()
    try:
        node.poll_remote()
        assert _next(node) == ("status", "HTTP 401: Bad credentials", STATUS_FAIL, REPO)
        assert node._ui_queue.empty()
    finally:
        node.shutdown()


def test_the_module_level_poll_remote_reaches_only_a_hosted_node(monkeypatch) -> None:
    import test_dispatcher_app as app

    woke: list[str] = []

    class _Stub:
        def poll_remote(self) -> None:
            woke.append("stub")

    app.poll_remote("nobody-here")
    assert woke == []
    monkeypatch.setitem(app._LIVE, "hosted", _Stub())
    app.poll_remote("hosted")
    assert woke == ["stub"]
