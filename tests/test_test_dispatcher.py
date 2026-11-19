"""Test Dispatcher: local skills, open pulls, and the work_order request."""

from __future__ import annotations

from pathlib import Path

import pytest

REPO = "https://github.com/acme/widgets"
SKILL = "Act on the open pull.\nKeep the branch's own changes.\n"


@pytest.fixture
def dpg_context():
    import dearpygui.dearpygui as dpg

    dpg.create_context()
    try:
        yield dpg
    finally:
        dpg.destroy_context()


def _skills(root: Path) -> None:
    skill = root / "setup-node"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(SKILL, encoding="utf-8")
    nested = root / "pack" / "visual-qa"
    nested.mkdir(parents=True)
    (nested / "SKILL.md").write_text("nested\n", encoding="utf-8")
    (root / "notes.md").write_text("not a skill\n", encoding="utf-8")
    (root / "empty").mkdir()
    (root / "empty" / "SKILL.md").write_text("   \n", encoding="utf-8")


def test_discover_skills_names_directories_that_hold_skill_md(tmp_path: Path) -> None:
    from test_dispatcher_app import discover_skills

    _skills(tmp_path)
    found = discover_skills(tmp_path)
    assert list(found) == ["empty", "pack/visual-qa", "setup-node"]
    assert found["setup-node"].name == "SKILL.md"
    assert discover_skills(tmp_path / "missing") == {}


@pytest.mark.canvas
def test_send_ticket_puts_the_skill_file_on_why(dpg_context, tmp_path: Path, monkeypatch) -> None:
    import test_dispatcher_app as app
    from test_dispatcher_app import PullTicket, TestDispatcher

    _skills(tmp_path)
    monkeypatch.setattr(TestDispatcher, "_connect_redis", lambda self: None)
    node = TestDispatcher()
    node._skills_root = tmp_path
    node._redis = object()
    node._current_repo_url = REPO
    app._LIVE["gate"] = node
    try:
        assert app.select_skill("gate", "nope") is False
        assert app.select_skill("gate", "setup-node") is True
        assert node._skill == "setup-node"

        node._rows[12] = PullTicket(12, "Add widget tests", f"{REPO}/pull/12", "feature", "dev")
        node._rows[3] = PullTicket(3, "orphan", "", "", "dev")
        assert app.list_tickets("gate")[0]["id"] == "12"
        assert app.send_ticket("gate", 3) is False
        assert app.send_ticket("gate", 99) is False

        sent: dict[str, dict] = {}

        def fake_dispatch(_client, _root, contract, **_kwargs):
            sent["contract"] = contract
            sent["pin"] = _kwargs.get("pin")
            return ["order-1"]

        monkeypatch.setattr(app, "dispatch_to_connected_sinks", fake_dispatch)
        assert app.send_ticket("gate", "12") is True
        contract = sent["contract"]
        assert sent["pin"] == "work_order"
        assert contract["what"] == "https://github.com/acme/widgets"
        assert contract["repo_url"] == contract["what"]
        assert contract["why"] == SKILL
        assert contract["instructions"] == SKILL
        assert contract["ref"] == "feature"
        assert contract["issue"] == "12"
        assert contract["fixes_pr"] == "12"
        assert contract["skill"] == "setup-node"
        assert contract["title"] == "Add widget tests"
        assert app.list_tickets("gate") == [
            {
                "id": "3",
                "title": "orphan",
                "url": "",
                "branch": "",
                "base": "dev",
            }
        ]

        node._rows[9] = PullTicket(9, "again", "", "feature", "dev")
        node._skill_paths["empty"] = tmp_path / "empty" / "SKILL.md"
        node._skill = "empty"
        assert app.send_ticket("gate", 9) is False
        assert 9 in node._rows
    finally:
        app._LIVE.pop("gate", None)


def test_fetch_queues_every_open_pull(monkeypatch) -> None:
    import test_dispatcher_app as app
    from samdesk_contracts.human_gate import GatePullRequest
    from test_dispatcher_app import TestDispatcher

    monkeypatch.setattr(TestDispatcher, "_connect_redis", lambda self: None)
    node = TestDispatcher()
    node._current_repo_url = REPO

    def fake_check(owner, repo, **_kwargs):
        assert (owner, repo) == ("acme", "widgets")
        return True, ""

    def fake_list(owner, repo, **_kwargs):
        assert (owner, repo) == ("acme", "widgets")
        return True, [GatePullRequest(7, "hello", f"{REPO}/pull/7", "topic", "main")], ""

    monkeypatch.setattr(app, "check_repo", fake_check)
    monkeypatch.setattr(app, "list_open_prs", fake_list)
    node._fetch_once()
    assert node._ui_queue.get_nowait()[:3] == ("status", "Connected — 1 open PR", app.STATUS_OK)
    kind, rows, url = node._ui_queue.get_nowait()
    assert kind == "sync" and url == REPO
    assert [(row.id, row.branch, row.base) for row in rows] == [(7, "topic", "main")]


@pytest.mark.canvas
def test_select_skill_updates_the_combo(dpg_context, tmp_path: Path, monkeypatch) -> None:
    import dearpygui.dearpygui as dpg
    import test_dispatcher_app as app
    from test_dispatcher_app import TestDispatcher

    _skills(tmp_path)
    monkeypatch.setattr(TestDispatcher, "_connect_redis", lambda self: None)
    node = TestDispatcher()
    node._root_tag = "gate"
    node._skills_root = tmp_path
    node._index_skills(prefer="setup-node")
    app._LIVE["gate"] = node
    try:
        with dpg.window():
            dpg.add_combo(tag="gate::skill_combo", items=["setup-node"], default_value="setup-node")
            dpg.add_input_int(tag="gate::max_depth", default_value=4)
        assert app.select_skill("gate", "pack/visual-qa") is True
        assert dpg.get_value("gate::skill_combo") == "pack/visual-qa"
        assert "pack/visual-qa" in dpg.get_item_configuration("gate::skill_combo")["items"]
        assert app.read_parameters("gate") == {"SKILL": "pack/visual-qa", "MAX_DEPTH": "4"}
    finally:
        app._LIVE.pop("gate", None)
