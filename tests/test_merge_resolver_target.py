"""Merge Resolver reads the cabled TARGET branch, not a hard-coded ``dev``."""

from __future__ import annotations

import pytest
from conftest import attach_git, signal_poll

pytestmark = pytest.mark.canvas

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
    harness.pump(2)


def _spy_list(monkeypatch):
    import merge_resolver_app as app

    seen: list = []
    real = app.list_merge_prs

    def spy(*args, **kwargs):
        seen.append(kwargs.get("base", "MISSING"))
        return real(*args, **kwargs)

    monkeypatch.setattr(app, "list_merge_prs", spy)
    return seen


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
    signal_poll(gate)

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


def test_no_target_lists_conflicts_on_every_base(fake_gh, harness, monkeypatch) -> None:
    """No TARGET cable does not fall back to ``dev``. Both bases show."""
    fake_gh.branches = ["main", "dev"]
    fake_gh.add_merge_fail(15, "ark", base="main", branch="fix-ark")
    fake_gh.add_merge_fail(16, "desk", base="dev", branch="fix-desk")
    seen = _spy_list(monkeypatch)

    gate = harness.drop("MergeResolver")
    attach_git(harness, gate, REPO_URL)
    signal_poll(gate)

    harness.wait_for_widget(gate, "issue_btn_15")
    assert gate.exists("issue_btn_16")
    assert seen == [None]
    assert "every base" in _lamp_tip(gate)
    assert _base_face(gate) == "every base"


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
    signal_poll(gate)
    harness.wait_for_widget(gate, "issue_btn_15")

    git.select("branch", "dev")
    harness.pump(4)
    assert not gate.exists("issue_btn_15")
    assert not gate.exists("issue_btn_16")

    signal_poll(gate)
    harness.wait_for_widget(gate, "issue_btn_16")
    assert not gate.exists("issue_btn_15")
    assert "base dev" in _lamp_tip(gate)
    assert _base_face(gate) == "dev"


def test_an_issue_target_is_not_a_branch(fake_gh, harness, monkeypatch) -> None:
    """``#N`` is ignored. The tooltip says so, and the list is every base."""
    fake_gh.branches = ["#15", "main", "dev"]
    fake_gh.add_merge_fail(15, "ark", base="main", branch="fix-ark")
    fake_gh.add_merge_fail(16, "desk", base="dev", branch="fix-desk")
    seen = _spy_list(monkeypatch)

    gate = harness.drop("MergeResolver")
    git = attach_git(harness, gate, REPO_URL)
    _cable_branch(harness, git, gate, "#15")
    signal_poll(gate)

    harness.wait_for_widget(gate, "issue_btn_15")
    assert gate.exists("issue_btn_16")
    assert seen == [None]
    tip = _lamp_tip(gate)
    assert "#15 is an issue, not a branch" in tip
    assert "every base" in tip
    assert "#15 is an issue, not a branch" in _status_tip(gate)
    assert _base_face(gate) == "every base"


@pytest.fixture
def dpg_context():
    import dearpygui.dearpygui as dpg

    dpg.create_context()
    try:
        yield dpg
    finally:
        dpg.destroy_context()


def test_empty_row_base_uses_the_cabled_target(dpg_context, monkeypatch) -> None:
    """Fix instructions use the cabled branch when the pull names no base."""
    import merge_resolver_app as app
    from merge_resolver_app import GateRow, MergeResolver

    monkeypatch.setattr(MergeResolver, "_connect_redis", lambda self: None)
    sent: list[dict] = []

    def capture(_client, _root, contract, **_kwargs):
        sent.append(dict(contract))
        return ["order-1"]

    monkeypatch.setattr(app, "dispatch_to_connected_inputs", capture)
    resolver = MergeResolver()
    resolver._redis = object()
    resolver._current_repo_url = REPO_URL
    resolver._root_tag = "merge"
    resolver._list_base = "main"
    resolver._rows[15] = GateRow(
        15, "conflict", f"{REPO_URL}/pull/15", "feature", ""
    )
    app._LIVE["merge"] = resolver
    try:
        assert app.send_ticket("merge", 15) is True
    finally:
        app._LIVE.pop("merge", None)
    text = sent[0]["instructions"]
    assert "into `main`" in text
    assert "into `dev`" not in text
