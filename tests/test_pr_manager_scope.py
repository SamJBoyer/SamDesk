"""PRManager Scope: clone a PR head locally without launching editors.

These tests stay off the canvas. Git work is real; ``open_in_editor`` is
exercised with a fake Popen so the real ``code`` / ``cursor`` CLIs never start.
"""

from __future__ import annotations

import subprocess
from pathlib import Path


def test_safe_repo_name_rejects_dot_segments() -> None:
    from samdesk_contracts.repo import repo_name_from_url, safe_repo_name

    assert safe_repo_name("widgets") == "widgets"
    for name in (".", "..", " .. "):
        try:
            safe_repo_name(name)
        except ValueError:
            pass
        else:
            raise AssertionError(name)
    for url in ("..", "https://github.com/acme/..", "https://github.com/acme/."):
        try:
            repo_name_from_url(url)
        except ValueError:
            pass
        else:
            raise AssertionError(url)


def _git(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.name=SamDesk Test",
            "-c",
            "user.email=test@samdesk.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)} failed in {cwd} (exit {result.returncode})\n"
            f"stdout: {result.stdout.strip()}\nstderr: {result.stderr.strip()}"
        )
    return result


def local_origin(root: Path) -> tuple[Path, Path]:
    """Bare origin plus a working clone used to publish ``refs/pull/*/head``."""
    root.mkdir(parents=True, exist_ok=True)
    seed = root / "seed"
    seed.mkdir()
    _git("init", "-b", "dev", ".", cwd=seed)
    (seed / "README.md").write_text("seed repo\n", encoding="utf-8")
    _git("add", "README.md", cwd=seed)
    _git("commit", "-m", "seed: initial commit", cwd=seed)
    origin = root / "origin.git"
    _git("clone", "--bare", str(seed), str(origin), cwd=root)
    work = root / "work"
    _git("clone", str(origin), str(work), cwd=root)
    return origin, work


def publish_pull_ref(
    origin: Path,
    work: Path,
    number: int,
    *,
    relpath: str = "pr.txt",
    text: str | None = None,
) -> None:
    """Push a GitHub-style ``refs/pull/<n>/head`` onto the local origin."""
    body = f"changes from pr {number}\n" if text is None else text
    target = work / relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")
    _git("add", "--", relpath, cwd=work)
    _git("commit", "-m", f"pr {number}", cwd=work)
    _git("push", str(origin), f"HEAD:refs/pull/{number}/head", cwd=work)


def test_pr_number_from_url() -> None:
    from pr_manager_app import pr_number_from_url

    assert pr_number_from_url("https://github.com/acme/widgets/pull/4") == 4
    assert pr_number_from_url("https://github.com/acme/widgets/pull/12/files") == 12
    assert pr_number_from_url("") is None
    assert pr_number_from_url("https://github.com/acme/widgets") is None


def test_pull_pr_checks_out_the_pull_ref(tmp_path: Path) -> None:
    from pr_manager_app import pull_pr

    origin, work = local_origin(tmp_path / "origin-root")
    publish_pull_ref(origin, work, 4)
    dest = pull_pr(
        url=str(origin),
        repo="widgets",
        pr_number=4,
        root=tmp_path / "Scope",
    )

    assert dest == tmp_path / "Scope" / "widgets" / "pr-4"
    assert (dest / ".git").exists()
    assert (dest / "pr.txt").read_text(encoding="utf-8") == "changes from pr 4\n"
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=dest).stdout.strip() == "pr-4"


def test_pull_pr_again_resets_to_the_new_head(tmp_path: Path) -> None:
    from pr_manager_app import pull_pr

    origin, work = local_origin(tmp_path / "origin-root")
    publish_pull_ref(origin, work, 4, text="first\n")
    root = tmp_path / "Scope"
    dest = pull_pr(url=str(origin), repo="widgets", pr_number=4, root=root)
    assert (dest / "pr.txt").read_text(encoding="utf-8") == "first\n"

    publish_pull_ref(origin, work, 4, text="second\n")
    again = pull_pr(url=str(origin), repo="widgets", pr_number=4, root=root)
    assert again == dest
    assert (dest / "pr.txt").read_text(encoding="utf-8") == "second\n"


def test_open_in_editor_requires_a_directory(tmp_path: Path) -> None:
    from pr_manager_app import open_in_editor

    ok, msg = open_in_editor("vscode", tmp_path / "missing")
    assert not ok
    assert "does not exist" in msg


def test_open_in_editor_launches_the_cli(monkeypatch, tmp_path: Path) -> None:
    import pr_manager_app

    calls: list[list[str]] = []

    class _Proc:
        pass

    def fake_popen(cmd, **_kwargs):
        calls.append(list(cmd))
        return _Proc()

    monkeypatch.setattr(pr_manager_app.subprocess, "Popen", fake_popen)

    ok, msg = pr_manager_app.open_in_editor("vscode", tmp_path)
    assert ok
    assert calls == [["code", str(tmp_path)]]
    assert "vscode" in msg

    ok, msg = pr_manager_app.open_in_editor("cursor", tmp_path)
    assert ok
    assert calls[-1] == ["cursor", str(tmp_path)]


def test_open_in_editor_reports_a_missing_cli(monkeypatch, tmp_path: Path) -> None:
    import pr_manager_app

    def fake_popen(cmd, **_kwargs):
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(pr_manager_app.subprocess, "Popen", fake_popen)
    ok, msg = pr_manager_app.open_in_editor("vscode", tmp_path)
    assert not ok
    assert "not found" in msg


def test_close_pr_closes_the_github_pr(monkeypatch) -> None:
    from samdesk_contracts.testing import FakeGh
    import pr_manager_app

    gh = FakeGh()
    gh.add_merge_success(4, "t4-ticket")
    monkeypatch.setattr(pr_manager_app, "github_request", gh)

    ok, msg = pr_manager_app.close_pr("acme", "widgets", 4)
    assert ok
    assert "4" in msg
    assert gh.pr_closes == 1
    assert gh.pull_requests[0].state == "closed"


def test_refresh_runs_only_after_poll_input(monkeypatch) -> None:
    """A waiter thread does not list PRs until poll_remote, and not again after."""
    import threading
    import time

    import pr_manager_app

    calls: list[tuple[str, str]] = []

    def fake_fetch(self, owner, repo):
        calls.append((owner, repo))
        return True, [], None, []

    monkeypatch.setattr(pr_manager_app.PRManager, "_fetch_merge_success", fake_fetch)
    node = pr_manager_app.PRManager()
    assert node._polls == 0
    assert not node._wake.is_set()
    assert node._poll_thread is None
    node._sync_url_from_connection = lambda: None
    node._current_repo_url = "https://github.com/acme/widgets"
    node._poll_thread = threading.Thread(
        target=node._poll_loop, name="pr-manager-poll-test", daemon=True
    )
    node._poll_thread.start()
    try:
        time.sleep(0.2)
        assert calls == []
        node._jobs.put((99, None))
        node._wake.set()
        time.sleep(0.2)
        assert calls == []
        pr_manager_app.poll_remote("missing")
        node.poll_remote()
        deadline = time.monotonic() + 2.0
        while not calls and time.monotonic() < deadline:
            time.sleep(0.02)
        assert calls == [("acme", "widgets")]
        time.sleep(0.2)
        assert calls == [("acme", "widgets")]
    finally:
        node.shutdown()


def _open_context():
    import dearpygui.dearpygui as dpg

    dpg.create_context()
    return dpg


def test_the_first_git_url_keeps_the_board(monkeypatch) -> None:
    """Cabling git records the URL. It does not wipe rows or fetch."""
    import pr_manager_app
    from pr_manager_app import MergeIssue

    dpg = _open_context()
    try:
        node = pr_manager_app.PRManager()
        node._items[4] = MergeIssue(4, "listed", "https://github.com/acme/widgets/pull/4")
        monkeypatch.setattr(
            pr_manager_app, "connected_git_url", lambda _tag: "https://github.com/acme/widgets"
        )
        node._sync_url_from_connection()
        assert node._current_repo_url == "https://github.com/acme/widgets"
        assert 4 in node._items
    finally:
        dpg.destroy_context()


def test_a_poll_for_the_previous_repo_does_not_repaint(monkeypatch) -> None:
    """Moving the GIT cable clears the board and drops a late result for the old URL."""
    import pr_manager_app
    from pr_manager_app import COLOR_OK, MergeIssue

    repo = "https://github.com/acme/widgets"
    other = "https://github.com/acme/other"
    dpg = _open_context()
    try:
        node = pr_manager_app.PRManager()
        node._current_repo_url = repo
        node._items[4] = MergeIssue(4, "old", f"{repo}/pull/4", repo_url=repo)
        node._dismissed.add(4)
        node._rejected.add(9)
        monkeypatch.setattr(pr_manager_app, "connected_git_url", lambda _tag: other)
        node._sync_url_from_connection()
        assert node._current_repo_url == other
        assert node._items == {}
        assert node._dismissed == set()
        assert node._rejected == set()

        applied: list[list[int]] = []
        node._sync_rows = lambda issues, unscored=None: applied.append(
            [issue.id for issue in issues]
        )
        stale = MergeIssue(4, "old", f"{repo}/pull/4")
        node._ui_queue.put(("sync", [stale], [], repo))
        node._ui_queue.put(("status", "Connected — 1 mergeable PR(s)", COLOR_OK, repo))
        node._ui_queue.put(("conn", True, repo))
        node._drain_ui_queue()
        assert applied == []
        assert stale.repo_url == ""

        fresh = MergeIssue(8, "new", f"{other}/pull/8")
        node._ui_queue.put(("sync", [fresh], [], other))
        node._ui_queue.put(("sync", [MergeIssue(3, "preview", "")], []))
        node._drain_ui_queue()
        assert applied == [[8], [3]]
        assert fresh.repo_url == other
    finally:
        dpg.destroy_context()


def test_reject_closes_the_repo_the_row_was_listed_for(monkeypatch) -> None:
    """Reject uses the URL stamped on the row, then ignores a completion for another repo."""
    import pr_manager_app
    from pr_manager_app import MergeIssue

    repo = "https://github.com/acme/widgets"
    other = "https://github.com/acme/other"
    closed: list[tuple[str, str, int]] = []

    def fake_close(owner: str, repo_name: str, number: int):
        closed.append((owner, repo_name, number))
        return True, f"Rejected PR #{number}"

    monkeypatch.setattr(pr_manager_app, "close_pr", fake_close)
    dpg = _open_context()
    try:
        node = pr_manager_app.PRManager()
        node._current_repo_url = other
        node._items[4] = MergeIssue(4, "ticket", f"{repo}/pull/4", repo_url=repo)
        node._on_reject("", None, 4)
        issue_id, queued_url = node._reject_jobs.get_nowait()
        assert (issue_id, queued_url) == (4, repo)

        node._do_reject(issue_id, queued_url)
        assert closed == [("acme", "widgets", 4)]

        hidden: list[int] = []
        node._hide_row = lambda issue_id, status, color: hidden.append(issue_id)
        node._drain_ui_queue()
        assert hidden == []
        assert 4 in node._items

        node._current_repo_url = repo
        node._ui_queue.put(("rejected", 4, "ticket", repo))
        node._drain_ui_queue()
        assert hidden == [4]
    finally:
        dpg.destroy_context()


def test_close_pr_reports_a_missing_pr(monkeypatch) -> None:
    from samdesk_contracts.testing import FakeGh
    import pr_manager_app

    monkeypatch.setattr(pr_manager_app, "github_request", FakeGh())
    ok, msg = pr_manager_app.close_pr("acme", "widgets", 9)
    assert not ok
    assert "9" in msg


def test_close_pr_never_raises(monkeypatch) -> None:
    import pr_manager_app

    def boom(*_args, **_kwargs):
        raise RuntimeError("down")

    monkeypatch.setattr(pr_manager_app, "github_request", boom)
    ok, msg = pr_manager_app.close_pr("acme", "widgets", 4)
    assert not ok
    assert "down" in msg


def test_a_raising_reject_does_not_stop_the_worker(monkeypatch) -> None:
    """One reject that raises queues reject_failed and leaves the worker up."""
    import queue
    import threading
    import time

    import pr_manager_app

    calls: list[int] = []

    def boom(_owner, _repo, number):
        calls.append(int(number))
        raise NameError("run_gh")

    monkeypatch.setattr(pr_manager_app, "close_pr", boom)
    node = pr_manager_app.PRManager()
    node._sync_url_from_connection = lambda: None
    node._current_repo_url = "https://github.com/acme/widgets"
    node._poll_thread = threading.Thread(
        target=node._poll_loop, name="pr-manager-reject-test", daemon=True
    )
    node._poll_thread.start()
    try:
        for issue_id in (4, 5):
            node._reject_jobs.put((issue_id, "https://github.com/acme/widgets"))
            node._wake.set()
            queued = None
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                try:
                    queued = node._ui_queue.get_nowait()
                except queue.Empty:
                    time.sleep(0.02)
                    continue
                break
            assert queued is not None
            assert queued[0] == "reject_failed"
            assert queued[1] == issue_id
            assert "run_gh" in queued[2]
            assert node._poll_thread.is_alive()
        assert calls == [4, 5]
    finally:
        node.shutdown()


def test_rate_limit_status_drops_the_request_id_and_logs_once(caplog) -> None:
    """A GitHub 403 carries a new request id every poll.

    Session logs then gained one ``pr_manager:`` line per poll, and the status
    row drew the sentence until the node clipped the request id.
    """
    import logging

    from pr_manager_app import COLOR_ERR, PRManager, _calm_status
    from samdesk_contracts.node_logging import clear_fe_error

    raw = (
        "HTTP 403: API rate limit exceeded for user ID 169560958. "
        "If you reach out to GitHub Support for help, please include the "
        "request ID E7E1:113739:55E0BE:11B8C98:6A12 and timestamp "
        "2026-10-22 15:30:00 UTC."
    )
    other = raw.replace("6A12", "99ZZ").replace("15:30:00", "15:31:07")
    secondary = (
        "HTTP 403: You have exceeded a secondary rate limit. Please wait a "
        "few minutes before you try again. If you reach out to GitHub "
        "Support for help, please include the request ID ABCD:1 and the "
        "timestamp 2026-10-22 15:32:00 UTC."
    )
    assert _calm_status(raw) == "Rate limit exceeded"
    assert _calm_status(other) == "Rate limit exceeded"
    assert _calm_status(secondary) == "Rate limit exceeded"
    assert "169560958" not in _calm_status(raw)
    assert "E7E1" not in _calm_status(raw)
    assert _calm_status("Pull failed: missing ref") == "Pull failed: missing ref"
    assert _calm_status("HTTP 404: Not Found") == "HTTP 404: Not Found"
    plain = (
        "HTTP 401: Bad credentials. If you reach out to GitHub Support for "
        "help, please include the request ID AAAA:1 and timestamp "
        "2026-10-22 15:30:00 UTC."
    )
    assert _calm_status(plain) == "HTTP 401: Bad credentials."

    dpg = _open_context()
    try:
        node = PRManager()
        node._root_tag = "pr-rate-limit"
        clear_fe_error("pr_manager", instance=node._root_tag)
        with caplog.at_level(logging.ERROR, logger="samdesk.canvas"):
            node._set_status(raw, COLOR_ERR)
            node._set_status(other, COLOR_ERR)
            node._set_status("Pull failed: missing ref", COLOR_ERR)
        assert [record.getMessage() for record in caplog.records] == [
            "pr_manager: Rate limit exceeded",
            "pr_manager: Pull failed: missing ref",
        ]
        assert all("E7E1" not in record.getMessage() for record in caplog.records)
    finally:
        dpg.destroy_context()
