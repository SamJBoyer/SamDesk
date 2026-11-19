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
    "TicketDispatcher": "ticket_dispatcher_app",
    "MergeResolver": "merge_resolver_app",
    "BranchSelector": "branch_selector_app",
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
        text = (ROOT / "source" / "nodes" / folder / "API.md").read_text(encoding="utf-8")
        block = text.split("<API>", 1)[1].split("</API>", 1)[0]
        names = re.findall(r"(?m)^([A-Z][A-Z0-9_]*)\(", block)
        assert names, folder
        module = __import__(module_name)
        for name in names:
            fn = getattr(module, name.lower(), None)
            assert callable(fn), f"{folder} {name}"


def test_node_entry_reexports_the_api() -> None:
    import merge_resolver_app
    import merge_resolver_node
    import branch_selector_app
    import branch_selector_node
    import ticket_dispatcher_app
    import ticket_dispatcher_node

    assert ticket_dispatcher_node.list_tickets is ticket_dispatcher_app.list_tickets
    assert ticket_dispatcher_node.send_ticket is ticket_dispatcher_app.send_ticket
    assert ticket_dispatcher_node.change_target_label is ticket_dispatcher_app.change_target_label
    assert ticket_dispatcher_node.poll_remote is ticket_dispatcher_app.poll_remote
    assert merge_resolver_node.list_tickets is merge_resolver_app.list_tickets
    assert merge_resolver_node.send_ticket is merge_resolver_app.send_ticket
    assert branch_selector_node.list_tickets is branch_selector_app.list_tickets
    assert branch_selector_node.send_tickets is branch_selector_app.send_tickets
    assert branch_selector_node.set_pr_box is branch_selector_app.set_pr_box
    assert branch_selector_node.set_green_box is branch_selector_app.set_green_box
    assert branch_selector_node.set_red_box is branch_selector_app.set_red_box
    assert branch_selector_node.poll_remote is branch_selector_app.poll_remote


def test_missing_host_does_not_call() -> None:
    import merge_resolver_app
    import branch_selector_app
    import ticket_dispatcher_app

    assert ticket_dispatcher_app.list_tickets("missing") == []
    assert ticket_dispatcher_app.send_ticket("missing", 1) is False
    assert ticket_dispatcher_app.change_target_label("missing", "docs") is False
    ticket_dispatcher_app.poll_remote("missing")

    assert merge_resolver_app.list_tickets("missing") == []
    assert merge_resolver_app.send_ticket("missing", 1) is False
    merge_resolver_app.poll_remote("missing")

    assert branch_selector_app.list_tickets("missing") == []
    assert branch_selector_app.send_tickets("missing", "main") is False
    assert branch_selector_app.set_pr_box("missing", True) is False
    assert branch_selector_app.set_green_box("missing", True) is False
    assert branch_selector_app.set_red_box("missing", True) is False
    branch_selector_app.poll_remote("missing")


def _host(module, node, tag: str = "gate") -> str:
    node._root_tag = tag
    module._LIVE[tag] = node
    return tag


@pytest.mark.canvas
def test_ticket_dispatcher_lists_sends_and_relabels(dpg_context, monkeypatch) -> None:
    import ticket_dispatcher_app as app
    from samdesk_contracts.wire.work import WorkUnrouted
    from ticket_dispatcher_app import IssueTicket, TicketDispatcher

    monkeypatch.setattr(TicketDispatcher, "_connect_redis", lambda self: None)
    node = TicketDispatcher()
    node._redis = object()
    _host(app, node)
    try:
        node._rows[41] = IssueTicket(41, "queued-ticket", "Do the thing.", REPO)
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

        def fake_dispatch(_client, _root, contract, **_kwargs):
            sent["contract"] = contract
            return {"order-1"}

        monkeypatch.setattr(app, "dispatch_to_connected_sinks", fake_dispatch)
        assert app.send_ticket("gate", "41") is True
        assert sent["contract"]["issue"] == "41"
        assert sent["contract"]["title"] == "queued-ticket"
        assert app.list_tickets("gate") == []

        node._rows[9] = IssueTicket(9, "stuck", "body", REPO)

        def unrouted(*_args, **_kwargs):
            raise WorkUnrouted("no sink")

        monkeypatch.setattr(app, "dispatch_to_connected_sinks", unrouted)
        assert app.send_ticket("gate", 9) is False
        assert 9 in node._rows

        assert app.change_target_label("gate", "docs") is True
        assert node._label == "docs"
        assert node._rows == {}
        assert app.change_target_label("gate", "  ") is True
        assert node._label == "agent-ready"
    finally:
        app._LIVE.pop("gate", None)


@pytest.mark.canvas
def test_ticket_dispatcher_label_updates_the_combo(dpg_context, monkeypatch) -> None:
    import dearpygui.dearpygui as dpg
    import ticket_dispatcher_app as app
    from ticket_dispatcher_app import TicketDispatcher

    monkeypatch.setattr(TicketDispatcher, "_connect_redis", lambda self: None)
    node = TicketDispatcher()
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


@pytest.mark.canvas
def test_merge_resolver_lists_and_sends(dpg_context, monkeypatch) -> None:
    import merge_resolver_app as app
    from merge_resolver_app import GateRow, MergeResolver

    monkeypatch.setattr(MergeResolver, "_connect_redis", lambda self: None)
    node = MergeResolver()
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

        def fake_dispatch(_client, _root, contract, **_kwargs):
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
