"""Public API on the gate nodes matches API.md and the row buttons.

The module functions and their re-exports are checked without a canvas. The
list, send and relabel calls run on the models in a headless
``ModelHost`` (the ``test_board_models`` fixtures: ``fake_redis``, no
GitHub). One canvas test checks the label combo draws the runner's label.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from samdesk_contracts.wire.work import load_work
from test_board_models import _issue_board, _merge_board, claims, conn, host, server  # noqa: F401

from issue_selector_model import IssueTicket
from merge_resolver_model import GateRow

ROOT = Path(__file__).resolve().parents[1]
NODES = {
    "IssueSelector": "issue_selector_app",
    "MergeResolver": "merge_resolver_app",
    "BranchSelector": "branch_selector_app",
}
REPO = "https://github.com/acme/widgets"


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
    import issue_selector_app
    import issue_selector_node

    assert issue_selector_node.list_tickets is issue_selector_app.list_tickets
    assert issue_selector_node.send_tickets is issue_selector_app.send_tickets
    assert issue_selector_node.change_target_label is issue_selector_app.change_target_label
    assert issue_selector_node.poll_remote is issue_selector_app.poll_remote
    assert merge_resolver_node.list_tickets is merge_resolver_app.list_tickets
    assert merge_resolver_node.send_ticket is merge_resolver_app.send_ticket
    assert branch_selector_node.list_tickets is branch_selector_app.list_tickets
    assert branch_selector_node.send_tickets is branch_selector_app.send_tickets
    assert branch_selector_node.highlight_ticket is branch_selector_app.highlight_ticket
    assert branch_selector_node.set_pr_box is branch_selector_app.set_pr_box
    assert branch_selector_node.set_green_box is branch_selector_app.set_green_box
    assert branch_selector_node.set_red_box is branch_selector_app.set_red_box
    assert branch_selector_node.poll_remote is branch_selector_app.poll_remote


def test_missing_host_does_not_call() -> None:
    import merge_resolver_app
    import branch_selector_app
    import issue_selector_app

    assert issue_selector_app.list_tickets("missing") == []
    assert issue_selector_app.send_tickets("missing", 1) is False
    assert issue_selector_app.change_target_label("missing", "docs") is False
    issue_selector_app.poll_remote("missing")

    assert merge_resolver_app.list_tickets("missing") == []
    assert merge_resolver_app.send_ticket("missing", 1) is False
    merge_resolver_app.poll_remote("missing")

    assert branch_selector_app.list_tickets("missing") == []
    assert branch_selector_app.send_tickets("missing", "main") is False
    assert branch_selector_app.set_pr_box("missing", True) is False
    assert branch_selector_app.set_green_box("missing", True) is False
    assert branch_selector_app.set_red_box("missing", True) is False
    branch_selector_app.poll_remote("missing")


def test_issue_selector_lists_sends_and_relabels(host, server) -> None:
    model, feed = _issue_board(host)
    host.add_member("factory", "CursorCloudFactory", None)  # back-end-only: no model
    server.client().pubsub().subscribe("WORK:factory")
    feed.put("repo", REPO)
    host.start()
    model._sync_tickets([IssueTicket(41, "queued-ticket", "Do the thing.", REPO)])
    assert host.call("gate", "LIST_TICKETS") == [
        {
            "id": "41",
            "title": "queued-ticket",
            "url": REPO,
            "failed": "",
            "reason": "",
        }
    ]
    assert host.call("gate", "SEND_TICKETS", {"ticket_id": "99"}) is False
    # No WORK_ORDER cable: nothing is routed, and the ticket stays.
    assert host.call("gate", "SEND_TICKETS", {"ticket_id": "41"}) is False
    assert [row["id"] for row in host.call("gate", "LIST_TICKETS")] == ["41"]

    host.connect(conn("gate", "work_order", "factory", "work_order", "work_order"))
    assert host.call("gate", "SEND_TICKETS", {"ticket_id": "41"}) is True
    (order_key,) = [key for key in server.hashes if key.startswith("WORK:")]
    contract = load_work(server.client(), order_key)
    assert contract["issue"] == "41"
    assert contract["title"] == "queued-ticket"
    assert host.call("gate", "LIST_TICKETS") == []

    assert host.call("gate", "CHANGE_TARGET_LABEL", {"label": "docs"}) is True
    assert model._label == "docs"
    assert host.call("gate", "LIST_TICKETS") == []
    assert host.call("gate", "CHANGE_TARGET_LABEL", {"label": "  "}) is True
    assert model._label == "agent-ready"


@pytest.mark.canvas
def test_issue_selector_label_updates_the_combo(harness) -> None:
    """The label combo draws the label the runner's model holds."""
    gate = harness.drop("IssueSelector")
    assert harness.act(gate, "CHANGE_TARGET_LABEL", label="docs") is True
    harness.wait_until(lambda: gate.get("label_combo") == "docs", message="the combo to show docs")
    assert "docs" in gate.items("label_combo")


def test_merge_resolver_lists_and_sends(host, server, claims) -> None:
    model, feed = _merge_board(host)
    server.client().pubsub().subscribe("WORK:factory")
    feed.put("repo", REPO)
    host.start()
    model._rows[12] = GateRow(12, "Add widget tests", f"{REPO}/pull/12", "feature", "dev")
    model._rows[3] = GateRow(3, "orphan", "", "", "dev")
    assert host.call("merge", "LIST_TICKETS") == [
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
    assert host.call("merge", "SEND_TICKET", {"ticket_id": "3"}) is False

    model._stale.add(12)
    assert host.call("merge", "SEND_TICKET", {"ticket_id": "12"}) is False
    model._stale.discard(12)

    assert host.call("merge", "SEND_TICKET", {"ticket_id": "12"}) is True
    (order_key,) = [key for key in server.hashes if key.startswith("WORK:")]
    contract = load_work(server.client(), order_key)
    assert contract["ref"] == "feature"
    assert contract["issue"] == "12"
    assert [row["id"] for row in host.call("merge", "LIST_TICKETS")] == ["3"]
    assert host.call("merge", "SEND_TICKET", {"ticket_id": "12"}) is False
