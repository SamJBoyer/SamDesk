"""Public API on the gate nodes matches API.md and the row buttons.

These stay off the canvas. A hosted tag is a live instance registered the
same way ``build_ui`` does; GitHub, Redis, and the editor CLIs are not called.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NODES = {
    "WorkDispatcher": "work_dispatcher_app",
    "AutoIntegrate": "auto_integrate_app",
    "PRManager": "pr_manager_app",
}
REPO = "https://github.com/acme/widgets"


@pytest.fixture
def dpg_context():
    import dearpygui.dearpygui as dpg

    dpg.create_context()
    try:
        yield dpg
    finally:
        dpg.destroy_context()


def test_api_md_names_are_module_functions() -> None:
    """Every name in the gate API blocks is a module-level callable."""
    for folder, module_name in NODES.items():
        text = (ROOT / "source" / "Nodes" / folder / "API.md").read_text(encoding="utf-8")
        block = text.split("<API>", 1)[1].split("</API>", 1)[0]
        names = re.findall(r"(?m)^([A-Z][A-Z0-9_]*)\(", block)
        assert names, folder
        module = __import__(module_name)
        for name in names:
            fn = getattr(module, name.lower(), None)
            assert callable(fn), f"{folder} {name}"


def test_node_entry_reexports_the_api() -> None:
    import auto_integrate_app
    import auto_integrate_node
    import pr_manager_app
    import pr_manager_node
    import work_dispatcher_app
    import work_dispatcher_node

    assert work_dispatcher_node.list_tickets is work_dispatcher_app.list_tickets
    assert work_dispatcher_node.send_ticket is work_dispatcher_app.send_ticket
    assert work_dispatcher_node.change_target_label is work_dispatcher_app.change_target_label
    assert work_dispatcher_node.poll_remote is work_dispatcher_app.poll_remote
    assert auto_integrate_node.list_tickets is auto_integrate_app.list_tickets
    assert auto_integrate_node.send_ticket is auto_integrate_app.send_ticket
    assert pr_manager_node.open_pr is pr_manager_app.open_pr
    assert pr_manager_node.pull is pr_manager_app.pull
    assert pr_manager_node.vscode is pr_manager_app.vscode
    assert pr_manager_node.cursor is pr_manager_app.cursor
    assert pr_manager_node.reject is pr_manager_app.reject
    assert pr_manager_node.dismiss is pr_manager_app.dismiss


def test_missing_host_does_not_call() -> None:
    import auto_integrate_app
    import pr_manager_app
    import work_dispatcher_app

    assert work_dispatcher_app.list_tickets("missing") == []
    assert work_dispatcher_app.send_ticket("missing", 1) is False
    assert work_dispatcher_app.change_target_label("missing", "docs") is False
    work_dispatcher_app.poll_remote("missing")

    assert auto_integrate_app.list_tickets("missing") == []
    assert auto_integrate_app.send_ticket("missing", 1) is False
    auto_integrate_app.poll_remote("missing")

    assert pr_manager_app.list_tickets("missing") == []
    assert pr_manager_app.open_pr("missing", 1) is False
    assert pr_manager_app.pull("missing", 1) is False
    assert pr_manager_app.vscode("missing", 1) is False
    assert pr_manager_app.cursor("missing", 1) is False
    assert pr_manager_app.reject("missing", 1) is False
    assert pr_manager_app.dismiss("missing", 1) is False
    pr_manager_app.poll_remote("missing")


def _host(module, node, tag: str = "gate") -> str:
    node._root_tag = tag
    module._LIVE[tag] = node
    return tag


def test_work_dispatcher_lists_sends_and_relabels(dpg_context, monkeypatch) -> None:
    import work_dispatcher_app as app
    from samdesk_contracts.wire.work import WorkUnrouted
    from work_dispatcher_app import IssueTicket, WorkDispatcher

    monkeypatch.setattr(WorkDispatcher, "_connect_redis", lambda self: None)
    node = WorkDispatcher()
    node._redis = object()
    _host(app, node)
    try:
        node._tickets[41] = IssueTicket(41, "queued-ticket", "Do the thing.", REPO)
        listed = app.list_tickets("gate")
        assert listed == [
            {
                "id": "41",
                "title": "queued-ticket",
                "url": REPO,
                "failed": "",
                "reason": "",
            }
        ]
        assert app.send_ticket("gate", 99) is False

        sent: dict[str, dict] = {}

        def fake_dispatch(_client, _root, contract):
            sent["contract"] = contract
            return {"order-1"}

        monkeypatch.setattr(app, "dispatch_to_connected_sinks", fake_dispatch)
        assert app.send_ticket("gate", "41") is True
        assert sent["contract"]["issue"] == "41"
        assert sent["contract"]["title"] == "queued-ticket"
        assert app.list_tickets("gate") == []

        node._tickets[9] = IssueTicket(9, "stuck", "body", REPO)

        def unrouted(*_args, **_kwargs):
            raise WorkUnrouted("no sink")

        monkeypatch.setattr(app, "dispatch_to_connected_sinks", unrouted)
        assert app.send_ticket("gate", 9) is False
        assert 9 in node._tickets

        assert app.change_target_label("gate", "docs") is True
        assert node._label == "docs"
        assert node._tickets == {}
        assert app.change_target_label("gate", "  ") is True
        assert node._label == "agent-ready"
    finally:
        app._LIVE.pop("gate", None)


def test_work_dispatcher_label_updates_the_combo(dpg_context, monkeypatch) -> None:
    import dearpygui.dearpygui as dpg
    import work_dispatcher_app as app
    from work_dispatcher_app import WorkDispatcher

    monkeypatch.setattr(WorkDispatcher, "_connect_redis", lambda self: None)
    node = WorkDispatcher()
    _host(app, node)
    try:
        with dpg.window():
            dpg.add_combo(
                tag="gate::label_combo",
                items=["agent-ready"],
                default_value="agent-ready",
            )
        assert app.change_target_label("gate", "docs") is True
        assert dpg.get_value("gate::label_combo") == "docs"
        assert "docs" in dpg.get_item_configuration("gate::label_combo")["items"]
    finally:
        app._LIVE.pop("gate", None)


def test_auto_integrate_lists_and_sends(dpg_context, monkeypatch) -> None:
    import auto_integrate_app as app
    from auto_integrate_app import AutoIntegrate, GateRow

    monkeypatch.setattr(AutoIntegrate, "_connect_redis", lambda self: None)
    node = AutoIntegrate()
    node._redis = object()
    node._current_repo_url = REPO
    _host(app, node)
    try:
        row = GateRow(12, "Add widget tests", f"{REPO}/pull/12", "feature", "dev")
        node._rows[12] = row
        node._rows[3] = GateRow(3, "orphan", "", "", "dev")
        assert app.list_tickets("gate") == [
            {
                "id": "12",
                "title": "Add widget tests",
                "url": f"{REPO}/pull/12",
                "branch": "feature",
                "base": "dev",
                "fixing": "",
            },
            {
                "id": "3",
                "title": "orphan",
                "url": "",
                "branch": "",
                "base": "dev",
                "fixing": "",
            },
        ]
        assert app.send_ticket("gate", 3) is False

        node._stale.add(12)
        assert app.send_ticket("gate", 12) is False
        node._stale.discard(12)

        sent: dict[str, dict] = {}

        def fake_dispatch(_client, _root, contract):
            sent["contract"] = contract
            return {"order-1"}

        monkeypatch.setattr(app, "dispatch_to_connected_sinks", fake_dispatch)
        assert app.send_ticket("gate", 12) is True
        assert sent["contract"]["ref"] == "feature"
        assert sent["contract"]["issue"] == "12"
        assert app.list_tickets("gate")[0]["fixing"] == "1"
        assert app.send_ticket("gate", 12) is False
    finally:
        app._LIVE.pop("gate", None)


def test_pr_manager_row_actions(dpg_context, monkeypatch) -> None:
    from pathlib import Path as FsPath

    import pr_manager_app as app
    from pr_manager_app import MergeIssue, PRManager

    node = PRManager()
    _host(app, node)
    try:
        item = MergeIssue(
            4,
            "t4-ticket",
            f"{REPO}/pull/4",
            repo_url=REPO,
        )
        node._items[4] = item
        assert app.list_tickets("gate") == [
            {
                "id": "4",
                "title": "t4-ticket",
                "pr_url": f"{REPO}/pull/4",
                "repo_url": REPO,
                "pulled": "",
            }
        ]
        assert app.open_pr("gate", "nope") is False
        assert app.pull("gate", 99) is False

        monkeypatch.setattr(app, "open_pr_url", lambda url, instance=None: (True, "Opened"))
        assert app.open_pr("gate", 4) is True

        assert app.pull("gate", "#4") is True
        assert node._jobs.get_nowait() == (4, None)

        assert app.vscode("gate", 4) is True
        assert node._jobs.get_nowait() == (4, "vscode")

        item.clone_path = FsPath("/tmp/checkout")
        monkeypatch.setattr(app, "is_clone", lambda path: True)
        monkeypatch.setattr(app, "open_in_editor", lambda editor, path: (editor == "cursor", "opened"))
        assert app.cursor("gate", 4) is True
        assert node._jobs.empty()
        assert app.list_tickets("gate")[0]["pulled"] == "1"
        assert app.vscode("gate", 4) is False

        assert app.reject("gate", 4) is True
        assert 4 in node._rejected
        reject_id, repo_url = node._reject_jobs.get_nowait()
        assert reject_id == 4
        assert repo_url == REPO

        assert app.dismiss("gate", 4) is True
        assert app.list_tickets("gate") == []
        assert 4 in node._dismissed
        assert app.dismiss("gate", 4) is False
    finally:
        app._LIVE.pop("gate", None)
