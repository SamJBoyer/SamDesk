"""Merge Resolver reads the cabled TARGET branch, not a hard-coded ``dev``."""

from __future__ import annotations

import pytest
from conftest import attach_git, signal_poll
from test_board_models import WAIT, _merge_board, claims, host, server  # noqa: F401 - fixtures

REPO_URL = "https://github.com/acme/widgets"


def _lamp_tip(gate) -> str:
    import dearpygui.dearpygui as dpg

    return str(dpg.get_value(f"{gate.tag('conn_light_dl')}::hover::tip_text"))


def _status_tip(gate) -> str:
    import dearpygui.dearpygui as dpg

    return str(dpg.get_value(f"{gate.tag('status_text')}::tip_text"))


def _base_face(gate) -> str:
    import dearpygui.dearpygui as dpg

    return str(dpg.get_value(gate.tag("base_text")))


def _cable_branch(harness, git, gate, branch: str) -> None:
    from samdesk_ui.cables import pin_tag

    harness.wait_until(
        lambda: branch in git.items("branch"),
        message=f"{branch} to be listed",
    )
    git.select("branch", branch)
    ok, note = harness.board.connect(
        pin_tag(git.tag_prefix, "target", "out"),
        pin_tag(gate.tag_prefix, "target", "in"),
    )
    assert ok, note
    harness.settle()


def _poll(harness, gate) -> None:
    """Fire WHEN on the board once the cabled repo has reached the runner's model."""
    harness.wait_until(
        lambda: bool(harness.live_model(gate)._current_repo_url),
        message="the repo to reach Merge Resolver",
    )
    signal_poll(gate, harness)


def _spy_list(monkeypatch):
    """Record the ``base`` of each ``list_merge_prs`` the runner's model makes."""
    import merge_resolver_model as model

    seen: list = []
    real = model.list_merge_prs

    def spy(*args, **kwargs):
        seen.append(kwargs.get("base", "MISSING"))
        return real(*args, **kwargs)

    monkeypatch.setattr(model, "list_merge_prs", spy)
    return seen


@pytest.mark.canvas
def test_cabled_target_is_the_list_base_and_a_main_conflict_appears(
    fake_gh, harness, monkeypatch
) -> None:
    """TARGET ``main`` is ``base`` on ``list_merge_prs``. The main conflict shows."""
    fake_gh.branches = ["main", "dev"]
    fake_gh.add_merge_fail(15, "ark", base="main", branch="fix-ark")
    fake_gh.add_merge_fail(16, "desk", base="dev", branch="fix-desk")
    seen = _spy_list(monkeypatch)

    gate = harness.drop("MergeResolver")
    assert gate.exists("target.in")
    git = attach_git(harness, gate, REPO_URL)
    _cable_branch(harness, git, gate, "main")
    _poll(harness, gate)

    harness.wait_for_widget(gate, "issue_btn_15")
    assert not gate.exists("issue_btn_16")
    assert seen == ["main"]
    assert _lamp_tip(gate).startswith("green: connected · blue: connecting · red: error")
    assert "grey" not in _lamp_tip(gate)
    assert "base main" in _lamp_tip(gate)
    assert "base main" in _status_tip(gate)
    assert gate.shown("status_text") is False
    assert gate.shown("base_text") is True
    assert _base_face(gate) == "main"


@pytest.mark.canvas
def test_no_target_lists_conflicts_on_every_base(fake_gh, harness, monkeypatch) -> None:
    """No TARGET cable does not fall back to ``dev``. Both bases show."""
    fake_gh.branches = ["main", "dev"]
    fake_gh.add_merge_fail(15, "ark", base="main", branch="fix-ark")
    fake_gh.add_merge_fail(16, "desk", base="dev", branch="fix-desk")
    seen = _spy_list(monkeypatch)

    gate = harness.drop("MergeResolver")
    attach_git(harness, gate, REPO_URL)
    _poll(harness, gate)

    harness.wait_for_widget(gate, "issue_btn_15")
    assert gate.exists("issue_btn_16")
    assert seen == [None]
    assert "every base" in _lamp_tip(gate)
    assert _base_face(gate) == "every base"


@pytest.mark.canvas
def test_changing_target_clears_the_old_base_until_the_next_poll(
    fake_gh, harness
) -> None:
    """A new TARGET drops the previous rows. The next WHEN reads the new base."""
    fake_gh.branches = ["main", "dev"]
    fake_gh.add_merge_fail(15, "ark", base="main", branch="fix-ark")
    fake_gh.add_merge_fail(16, "desk", base="dev", branch="fix-desk")

    gate = harness.drop("MergeResolver")
    git = attach_git(harness, gate, REPO_URL)
    _cable_branch(harness, git, gate, "main")
    _poll(harness, gate)
    harness.wait_for_widget(gate, "issue_btn_15")

    git.select("branch", "dev")
    harness.settle()
    harness.wait_until(
        lambda: harness.live_model(gate)._list_base == "dev" and not gate.exists("issue_btn_15"),
        message="the new TARGET to clear the board",
    )
    assert not gate.exists("issue_btn_15")
    assert not gate.exists("issue_btn_16")

    _poll(harness, gate)
    harness.wait_for_widget(gate, "issue_btn_16")
    assert not gate.exists("issue_btn_15")
    assert "base dev" in _lamp_tip(gate)
    assert _base_face(gate) == "dev"


@pytest.mark.canvas
def test_an_issue_target_is_not_a_branch(fake_gh, harness, monkeypatch) -> None:
    """``#N`` is ignored. The tooltip says so, and the list is every base."""
    fake_gh.branches = ["#15", "main", "dev"]
    fake_gh.add_merge_fail(15, "ark", base="main", branch="fix-ark")
    fake_gh.add_merge_fail(16, "desk", base="dev", branch="fix-desk")
    seen = _spy_list(monkeypatch)

    gate = harness.drop("MergeResolver")
    git = attach_git(harness, gate, REPO_URL)
    _cable_branch(harness, git, gate, "#15")
    _poll(harness, gate)

    harness.wait_for_widget(gate, "issue_btn_15")
    assert gate.exists("issue_btn_16")
    assert seen == [None]
    tip = _lamp_tip(gate)
    assert "#15 is an issue, not a branch" in tip
    assert "every base" in tip
    assert "#15 is an issue, not a branch" in _status_tip(gate)
    assert _base_face(gate) == "every base"


def test_empty_row_base_uses_the_cabled_target(fake_gh, host, server, claims) -> None:
    """Fix instructions use the cabled branch when the pull names no base (headless model)."""
    from merge_resolver_model import GateRow
    from samdesk_contracts.wire.work import load_work

    model, feed = _merge_board(host)
    server.client().pubsub().subscribe("WORK:factory")
    feed.put("repo", REPO_URL)
    feed.put("target", "main")
    host.start()
    assert host.scheduler.run_until(lambda: model._list_base == "main", timeout=WAIT)
    model._rows[15] = GateRow(15, "conflict", f"{REPO_URL}/pull/15", "feature", "")

    assert host.call("merge", "SEND_TICKET", {"ticket_id": "15"}) is True
    (order_key,) = [key for key in server.hashes if key.startswith("WORK:")]
    text = load_work(server.client(), order_key)["instructions"]
    assert "into `main`" in text
    assert "into `dev`" not in text
