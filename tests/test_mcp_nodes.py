"""Every catalog node through MCP ``call_action``.

Per node: its declared pins are the pins it builds, each read-only action runs
and returns the shape it documents, and a mutating action runs against fakes
(``fake_gh``, the test Redis). Nothing here reaches GitHub or Cursor.
"""

from __future__ import annotations

import json

import pytest

from samdesk_contracts import discover_frontends

pytestmark = pytest.mark.canvas

REPO = "https://github.com/acme/widgets"
SPECS = discover_frontends()
NODES = sorted(SPECS)
# Arguments for the read-only actions that take one.
READ_ARGS = {("CursorRemoteFactory", "get_completed_order_status"): {"order_id": "no-such-order"}}


def add(mcp, node: str, nickname: str, **extra) -> str:
    return mcp.call("add_node", {"node": node, "nickname": nickname, **extra})["member_id"]


def cable(mcp, src: str, src_pin: str, dst: str, dst_pin: str) -> None:
    mcp.call("connect", {"src_member_id": src, "src_pin": src_pin, "dst_member_id": dst, "dst_pin": dst_pin})


def member(mcp, member_id: str) -> dict:
    return next(m for m in mcp.call("get_graph")["members"] if m["member_id"] == member_id)


def listen(redis_client, input_id: str):
    from samdesk_contracts.wire import work as work_wire
    from samdesk_contracts.wire.signal import FieldInbox

    inbox = FieldInbox(redis_client, work_wire.work_channel(input_id))
    inbox.listen()
    return inbox


@pytest.mark.parametrize("name", NODES)
def test_declared_pins_are_the_pins_the_node_builds(name: str, mcp, redis_client) -> None:
    member_id = add(mcp, name, f"{name} under test")
    live = {(p["name"], p["kind"], p["role"]) for p in member(mcp, member_id)["pins"]}
    declared = {(p.name, p.kind, p.role) for p in SPECS[name].pins}
    assert live == declared
    required = {p["name"] for p in member(mcp, member_id)["pins"] if p["required"]}
    assert required == {p.name for p in SPECS[name].pins if p.required}


@pytest.mark.parametrize("name", NODES)
def test_read_only_actions_run_through_call_action(name: str, mcp, redis_client) -> None:
    member_id = add(mcp, name, f"{name} under test")
    listed = mcp.call("list_actions", {"member_id": member_id})["actions"]
    assert [a["name"] for a in listed] == [a.name for a in SPECS[name].actions]
    if not listed:
        message = mcp.error("call_action", {"member_id": member_id, "action": "ANYTHING"})
        assert "has no actions" in message
        return
    for action in listed:
        if not action["read_only"]:
            continue
        args = READ_ARGS.get((name, action["name"]))
        result = mcp.call(
            "call_action",
            {"member_id": member_id, "action": action["name"], **({"args": args} if args else {})},
        )
        assert result["read_only"] is True
        value = result["result"]
        if action["returns"].startswith("["):
            assert isinstance(value, list), (action["name"], value)
        else:
            assert isinstance(value, str), (action["name"], value)


# --- one mutating action per node, against fakes ---


def test_issue_selector_changes_its_label_and_polls(mcp_harness, mcp, fake_gh, redis_client) -> None:
    fake_gh.add_issue(7, "Needs triage", labels=("triage",))
    fake_gh.labels.append("triage")
    repo = add(mcp, "GhAccessNode", "Repo", parameters={"GIT_URL": REPO})
    intake = add(mcp, "IssueSelector", "Triage")
    cable(mcp, repo, "repo", intake, "repo")
    assert mcp.action(intake, "CHANGE_TARGET_LABEL", {"label": "triage"}) is True
    assert mcp.action(intake, "POLL_REMOTE") is None
    assert mcp.call("wait", {"member_id": intake, "status_contains": "1 triage issue", "seconds": 10})["met"]
    assert [t["id"] for t in mcp.action(intake, "LIST_TICKETS")] == ["7"]
    assert member(mcp, intake)["parameters"]["ISSUE_LABEL"] == "triage"
    # A dispatch with no work stage cabled does not land, and says so.
    assert mcp.action(intake, "SEND_TICKETS", {"ticket_id": "7"}) is False
    assert mcp.action(intake, "SEND_TICKETS", {"ticket_id": "999"}) is False


def test_merge_resolver_sends_a_conflicting_pull_to_be_fixed(mcp_harness, mcp, fake_gh, redis_client, workorders) -> None:
    import task_stage_app

    fake_gh.add_merge_fail(12, "Rework the parser", branch="feature/parser")
    repo = add(mcp, "GhAccessNode", "Repo", parameters={"GIT_URL": REPO})
    resolver = add(mcp, "MergeResolver", "Conflicts")
    stage = add(mcp, "TaskStage", "Stage")
    factory = add(mcp, "CursorCloudFactory", "Cloud agents")
    cable(mcp, repo, "repo", resolver, "repo")
    cable(mcp, resolver, "work_order", stage, "work_order")
    cable(mcp, stage, "task", factory, "task")
    assert task_stage_app.ensure_listen(f"samdesk::{stage}")
    heard = listen(redis_client, factory)
    assert mcp.action(resolver, "POLL_REMOTE") is None
    assert mcp.call("wait", {"member_id": resolver, "status_contains": "1 conflict", "seconds": 10})["met"]
    (ticket,) = mcp.action(resolver, "LIST_TICKETS")
    assert ticket["id"] == "12" and ticket["branch"] == "feature/parser" and ticket["fixing"] == ""
    assert mcp.action(resolver, "SEND_TICKET", {"ticket_id": "12"}) is True
    mcp_harness.wait_until(
        lambda: any(f.get("input_id") == factory for _i, f in workorders()),
        message="the fix order to reach the factory",
    )
    (order,) = [f for _i, f in workorders() if f.get("input_id") == factory]
    assert order["fixes_pr"] == "12" and order["ref"] == "feature/parser"
    assert heard.drain(timeout=2.0)
    assert mcp.action(resolver, "LIST_TICKETS")[0]["fixing"] == "1"
    assert mcp.action(resolver, "SEND_TICKET", {"ticket_id": "12"}) is False


def test_branch_selector_filters_pulls_and_broadcasts_the_branch(
    mcp_harness, mcp, fake_gh, redis_client
) -> None:
    from samdesk_canvas.board.samdesk_member import hosted_node_tag
    from samdesk_ui.cables import pin_tag

    fake_gh.branches = ["main", "feature/exporter"]
    fake_gh.add_pull_request(31, title="Add the exporter", head="feature/exporter", mergeable=True)
    repo = add(mcp, "GhAccessNode", "Repo", parameters={"GIT_URL": REPO})
    board = add(mcp, "BranchSelector", "Branches")
    cable(mcp, repo, "repo", board, "repo")
    assert mcp.action(board, "SET_GREEN_BOX", {"value": True}) is False
    assert mcp.action(board, "SET_PR_BOX", {"value": True}) is True
    assert mcp.action(board, "SET_GREEN_BOX", {"value": True}) is True
    assert member(mcp, board)["parameters"]["PR"] == "1"
    assert member(mcp, board)["parameters"]["GREEN"] == "1"
    assert mcp.action(board, "POLL_REMOTE") is None
    mcp_harness.wait_until(
        lambda: [t["id"] for t in mcp.action(board, "LIST_TICKETS")] == ["feature/exporter"],
        message="the mergeable branch to be listed",
    )
    listed = mcp.action(board, "LIST_TICKETS")[0]
    assert listed["branch"] == "feature/exporter"
    assert listed["pr"] == 31 and listed["mergeable"] is True
    assert mcp.action(board, "SEND_TICKETS", {"ticket_id": "main"}) is False
    assert mcp.action(board, "SEND_TICKETS", {"ticket_id": "feature/exporter"}) is True
    tag = hosted_node_tag(board)
    assert mcp_harness.board.cables.values.get(pin_tag(tag, "target", "out")) == {
        "ref": "feature/exporter"
    }
    # WHEN is a pulse. Frames after the send fade it, so the value is not still 1.


def test_cloud_factory_refuses_a_queued_order_and_dismisses_it(mcp_harness, mcp, redis_client) -> None:
    from samdesk_contracts.wire import work as work_wire

    factory = add(mcp, "CursorCloudFactory", "Cloud agents")
    heard = listen(redis_client, factory)
    order_id = work_wire.dispatch_work(
        redis_client,
        factory,
        {
            "order_id": work_wire.new_order_id(),
            "repo_url": REPO,
            "title": "Queued by the test",
            "instructions": "do the thing",
            "graphtype": "CursorCloudFactory",
        },
    )
    assert heard.drain(timeout=2.0)
    mcp_harness.wait_until(
        lambda: [o["order_id"] for o in mcp.action(factory, "LIST_QUEUED_ORDERS")] == [order_id],
        message="the order to show as queued",
    )
    assert mcp.action(factory, "ABORT_CLOUD_AGENT", {"agent_id": "bc-not-running"}) is False
    assert mcp.action(factory, "REMOVE_QUEUED_ORDER", {"order_id": "not-queued"}) is False
    assert mcp.action(factory, "REMOVE_QUEUED_ORDER", {"order_id": order_id}) is True
    mcp_harness.wait_until(
        lambda: mcp.action(factory, "LIST_QUEUED_ORDERS") == [],
        message="the queue to empty",
    )
    mcp_harness.wait_until(
        lambda: [(o["order_id"], o["status"]) for o in mcp.action(factory, "LIST_COMPLETED_ORDERS")]
        == [(order_id, "cancelled")],
        message="the cancelled order to show as completed",
    )
    assert mcp.action(factory, "DISMISS_COMPLETED_ORDER", {"order_id": order_id}) is True
    assert mcp.action(factory, "LIST_COMPLETED_ORDERS") == []


def test_remote_factory_selects_a_machine(mcp_harness, mcp, redis_client) -> None:
    from samdesk_contracts.wire import remote as remote_wire

    redis_client.hset(remote_wire.CLOUDMACHINES_KEY, "names", json.dumps(["bench-mac", "lab-pc"]))
    factory = add(mcp, "CursorRemoteFactory", "Bench agents")
    mcp_harness.wait_until(
        lambda: mcp.action(factory, "list_available_remote") == ["bench-mac", "lab-pc"],
        message="the machines to be listed",
    )
    assert mcp.action(factory, "select_available_remote", {"remote_id": "not-a-machine"}) is False
    assert mcp.action(factory, "select_available_remote", {"remote_id": "lab-pc"}) is True
    assert redis_client.hget(remote_wire.CLOUDTARGET_PREFIX + factory, "machine") == "lab-pc"
    assert mcp.action(factory, "remove_queued_order", {"order_id": "not-queued"}) is False
    assert mcp.action(factory, "abort_cloud_agent", {"order_id": "not-running"}) is False
    assert mcp.action(factory, "dismiss_completed_order", {"order_id": "not-there"}) is False


def test_folder_broadcasts_a_grant_by_name(mcp_harness, mcp, monkeypatch, tmp_path) -> None:
    notes = tmp_path / "notes"
    notes.mkdir()
    monkeypatch.setenv("SAMDESK_FOLDERS", json.dumps({"notes": str(notes)}))
    folder = add(mcp, "Folder", "Notes folder")
    assert mcp.action(folder, "LIST_FOLDERS") == [{"name": "notes", "writable": False}]
    assert mcp.action(folder, "SET_FOLDER", {"name": "notes"}) is None
    assert member(mcp, folder)["parameters"]["FOLDER"] == "notes"
    assert str(notes) not in json.dumps(mcp.call("read_node", {"member_id": folder}))


def test_cursor_skill_lists_and_selects_through_call_action(mcp_harness, mcp, fake_gh) -> None:
    from cursor_skill_app import command_for
    from samdesk_ui.cables import pin_tag

    body = "Follow the policy.\n"
    fake_gh.add_file(".cursor/skills/setup-node/SKILL.md", body)
    repo = add(mcp, "GhAccessNode", "Repo", parameters={"GIT_URL": REPO})
    skill = add(mcp, "CursorSkill", "Skill")
    cable(mcp, repo, "repo", skill, "repo")
    assert mcp.call("wait", {"member_id": skill, "status_contains": "connected", "seconds": 10})["met"]
    assert mcp.action(skill, "LIST_SKILLS") == ["setup-node"]
    assert mcp.action(skill, "SELECT_SKILL", {"skill": "no-such"}) is False
    assert mcp.action(skill, "SELECT_SKILL", {"skill": "setup-node"}) is True
    assert member(mcp, skill)["parameters"]["SKILL"] == "setup-node"
    sent = command_for("setup-node", body).strip()
    assert mcp_harness.board.cables.values.get(pin_tag(f"samdesk::{skill}", "command", "out")) == {
        "instructions": sent,
        "title": sent.splitlines()[0],
    }


def test_gh_access_node_sets_its_url_and_reports_the_lamp(mcp_harness, mcp, fake_gh) -> None:
    repo = add(mcp, "GhAccessNode", "Repo")
    assert mcp.action(repo, "get_remote_status") == "idle"
    assert mcp.action(repo, "set_gh_url", {"url": REPO}) is None
    mcp_harness.wait_until(
        lambda: mcp.action(repo, "get_remote_status") == "reachable", message="the repo check"
    )
    assert member(mcp, repo)["parameters"]["GIT_URL"] == REPO
    assert fake_gh.repo_views >= 1


def test_issue_builder_file_issue_without_a_repo_files_nothing(mcp_harness, mcp, fake_gh) -> None:
    builder = add(mcp, "IssueBuilder", "New issue", parameters={"DRAFT": "The export button does nothing"})
    assert mcp.action(builder, "FILE_ISSUE") is None
    mcp_harness.pump(5)
    node = mcp.call("read_node", {"member_id": builder})
    assert node["last_error"] == "unplugged"
    assert not [call for call in fake_gh.calls if call[0] == "POST"]
    described = mcp.call("describe_graph")
    assert any("required repo input 'repo' is not connected" in line for line in described["needs_attention"])
    assert any("reports an error: unplugged" in line for line in described["needs_attention"])


def test_model_queues_and_broadcasts_a_model(mcp_harness, mcp) -> None:
    model = add(mcp, "Model", "Coder")
    assert mcp.action(model, "SELECT_MODEL", {"model": ""}) is False
    assert mcp.action(model, "USE_MODEL", {"model": "not-queued"}) is False
    assert mcp.action(model, "SELECT_MODEL", {"model": "composer-2.5"}) is True
    assert mcp.action(model, "USE_MODEL", {"model": "composer-2.5"}) is True
    assert member(mcp, model)["parameters"]["CHOSEN"] == "composer-2.5"


def test_pulse_fires_the_node_cabled_to_it(mcp_harness, mcp, fake_gh, redis_client) -> None:
    fake_gh.add_issue(5, "Fix the flaky test")
    repo = add(mcp, "GhAccessNode", "Repo", parameters={"GIT_URL": REPO})
    tick = add(mcp, "Pulse", "Poll now")
    intake = add(mcp, "IssueSelector", "Bug intake")
    cable(mcp, repo, "repo", intake, "repo")
    cable(mcp, tick, "when", intake, "when")
    assert mcp.action(intake, "LIST_TICKETS") == []
    assert mcp.action(tick, "PULSE") is None
    mcp_harness.wait_until(
        lambda: [t["id"] for t in mcp.action(intake, "LIST_TICKETS")] == ["5"],
        message="the pulse to poll the dispatcher",
    )


def test_switch_toggles_its_route(mcp_harness, mcp, redis_client) -> None:
    switch = add(mcp, "Switch", "Cloud or bench")
    assert member(mcp, switch)["parameters"]["ROUTE"] == "upper"
    assert mcp.action(switch, "TOGGLE") is None
    assert member(mcp, switch)["parameters"]["ROUTE"] == "lower"
    assert mcp.action(switch, "TOGGLE") is None
    assert member(mcp, switch)["parameters"]["ROUTE"] == "upper"


def test_freehand_command_inserts_a_prompt(mcp_harness, mcp) -> None:
    node = add(mcp, "FreehandCommand", "Prompt")
    assert member(mcp, node)["parameters"].get("PROMPT", "") == ""
    assert mcp.action(node, "INSERT_PROMPT", {"prompt": "fix the gate"}) is True
    assert member(mcp, node)["parameters"]["PROMPT"] == "fix the gate"
    assert mcp.action(node, "INSERT_PROMPT", {"prompt": "line one\nline two"}) is True
    assert member(mcp, node)["parameters"]["PROMPT"] == "line one\nline two"


def test_work_stage_stamp_runs(mcp_harness, mcp, redis_client) -> None:
    stage = add(mcp, "TaskStage", "Stage")
    assert mcp.action(stage, "STAMP") is None
    node = mcp.call("read_node", {"member_id": stage})
    assert node["last_error"] == "" and node["hosted"] is True
    described = mcp.call("describe_graph")["needs_attention"]
    assert sum("‘Stage’ (TaskStage): required" in line for line in described) == 3
