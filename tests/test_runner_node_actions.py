"""Node action coverage through the headless runner's real Redis protocol."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

from samdesk_contracts import discover_frontends
from samdesk_contracts import discover_frontends
from samdesk_contracts.runner import protocol as rp
from samdesk_runtime.runner import GraphRunner

SPECS = discover_frontends()
NODES = sorted(SPECS)
READ_ARGS = {("CursorRemoteFactory", "get_completed_order_status"): {"order_id": "no-such-order"}}


def ask(client, request: rp.Request, timeout: float = 20.0) -> rp.Reply:
    client.xadd(request.stream, request.fields(), maxlen=rp.STREAM_MAXLEN, approximate=True)
    key = rp.reply_key(request.id)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for _stream, entries in client.xread({key: "0"}, count=1, block=500) or ():
            client.delete(key)
            return rp.parse_reply(entries[0][1])
    return rp.timeout_reply(request.id)


def record(member_id: str, node_name: str, **extra: Any) -> dict[str, Any]:
    return {
        "type": "samdesk",
        "member_id": member_id,
        "node_name": node_name,
        "position": [0.0, 0.0],
        **extra,
    }


@pytest.fixture
def node_runner(redis_client, tmp_path: Path, fake_gh):
    """One real GraphRunner, with a fake Supervisor for backend declarations."""
    graph = f"node-actions-{uuid.uuid4().hex[:10]}"
    graphs = tmp_path / "graphs"
    graphs.mkdir()
    (graphs / f"{graph}.json").write_text(
        json.dumps({"members": {}, "connections": []}), encoding="utf-8"
    )
    runner = GraphRunner(
        graph,
        runner_id=uuid.uuid4().hex,
        redis_url=os.environ["REDIS_URL"],
        graphs_root=graphs,
        supervisor_grace=None,
        hard_exit=False,
        heartbeat_interval=0.5,
    )
    # The model host may request backends while opening members. Answer those
    # requests locally so this test never relies on an operator Supervisor.
    stop = threading.Event()
    try:
        redis_client.xgroup_create(rp.BACKEND_STREAM, rp.SUPERVISOR_GROUP, id="0", mkstream=True)
    except Exception:  # BUSYGROUP
        pass

    def answer_backends() -> None:
        while not stop.is_set():
            try:
                batches = redis_client.xreadgroup(
                    rp.SUPERVISOR_GROUP, "node-action-test", {rp.BACKEND_STREAM: ">"}, count=10, block=100
                )
                for _stream, entries in batches or ():
                    for entry_id, fields in entries:
                        request = rp.parse_request(fields, rp.BACKEND)
                        result = {"unique_id": f"test-{request.body['member_id']}", "launched": True}
                        reply = rp.reply_ok(request.id, result)
                        redis_client.xadd(request.reply_key, reply.fields())
                        redis_client.expire(request.reply_key, rp.REPLY_TTL_SEC)
                        redis_client.xack(rp.BACKEND_STREAM, rp.SUPERVISOR_GROUP, entry_id)
            except Exception:  # the fixture is stopping
                return

    responder = threading.Thread(target=answer_backends, daemon=True)
    responder.start()
    runner.open()
    thread = threading.Thread(target=runner.serve, daemon=True)
    thread.start()
    try:
        yield graph, redis_client
    finally:
        stop.set()
        runner.scheduler.stop()
        thread.join(timeout=5)
        runner.close()
        responder.join(timeout=2)


def add(graph: str, client, node_name: str, **extra: Any) -> str:
    member_id = f"m-{uuid.uuid4().hex[:8]}"
    reply = ask(client, rp.design_add_member(graph, record(member_id, node_name, **extra)))
    assert reply.ok, reply
    return member_id


def snapshot(client, graph: str, member_id: str):
    fields = client.hgetall(rp.member_key(graph, member_id))
    return rp.parse_member_snapshot(fields) if fields else None


def wait_snapshot(client, graph: str, member_id: str, predicate, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = snapshot(client, graph, member_id)
        if value is not None and predicate(value):
            return value
        time.sleep(0.02)
    value = snapshot(client, graph, member_id)
    assert value is not None and predicate(value), value
    return value


def action(graph: str, client, member_id: str, name: str, args=None):
    reply = ask(client, rp.action_call(graph, member_id, name, args))
    assert reply.ok, reply
    return reply.result


def connect(graph: str, client, src: str, src_pin: str, dst: str, dst_pin: str, kind: str) -> None:
    connection = {
        "src": {"member_id": src, "name": src_pin, "role": "out"},
        "dst": {"member_id": dst, "name": dst_pin, "role": "in"},
        "kind": kind,
    }
    reply = ask(client, rp.design_connect(graph, connection))
    assert reply.ok, reply


@pytest.mark.parametrize("name", NODES)
def test_read_only_actions_run_through_headless_runner(name: str, node_runner) -> None:
    graph, client = node_runner
    member_id = add(graph, client, name)
    spec = SPECS[name]
    if not spec.actions:
        # Nodes with no public actions include VisionBoard (no runner model)
        # and WorkOrderStage (its ``inputs`` instance data is not an action API).
        return

    for action in spec.actions:
        if not action.read_only:
            continue
        args = READ_ARGS.get((name, action.name))
        reply = ask(client, rp.action_call(graph, member_id, action.name, args))
        assert reply.ok, (name, action.name, reply)
        value = reply.result
        if action.returns.startswith("["):
            assert isinstance(value, list), (name, action.name, value)
        elif action.returns in {"object", "dict", "Mapping"}:
            assert isinstance(value, dict), (name, action.name, value)
        else:
            assert isinstance(value, str), (name, action.name, value)


def test_mutating_node_actions_update_model_state_through_protocol(node_runner) -> None:
    graph, client = node_runner

    switch = add(graph, client, "Switch")
    assert wait_snapshot(client, graph, switch, lambda s: "ROUTE" in s.parameters).parameters["ROUTE"] == "upper"
    assert action(graph, client, switch, "TOGGLE") is None
    assert wait_snapshot(client, graph, switch, lambda s: s.parameters.get("ROUTE") == "lower").parameters["ROUTE"] == "lower"
    assert action(graph, client, switch, "TOGGLE") is None
    assert wait_snapshot(client, graph, switch, lambda s: s.parameters.get("ROUTE") == "upper").parameters["ROUTE"] == "upper"

    model = add(graph, client, "Model")
    assert action(graph, client, model, "SELECT_MODEL", {"model": ""}) is False
    assert action(graph, client, model, "USE_MODEL", {"model": "not-queued"}) is False
    assert action(graph, client, model, "SELECT_MODEL", {"model": "composer-2.5"}) is True
    assert action(graph, client, model, "USE_MODEL", {"model": "composer-2.5"}) is True
    assert wait_snapshot(client, graph, model, lambda s: s.parameters.get("CHOSEN") == "composer-2.5").parameters["CHOSEN"] == "composer-2.5"

    prompt = add(graph, client, "FreehandCommand")
    assert action(graph, client, prompt, "INSERT_PROMPT", {"prompt": "fix the gate"}) is True
    assert wait_snapshot(client, graph, prompt, lambda s: s.parameters.get("PROMPT") == "fix the gate").parameters["PROMPT"] == "fix the gate"
    assert action(graph, client, prompt, "INSERT_PROMPT", {"prompt": "line one\nline two"}) is True
    assert wait_snapshot(client, graph, prompt, lambda s: s.parameters.get("PROMPT") == "line one\nline two").parameters["PROMPT"] == "line one\nline two"


def test_unplugged_issue_builder_files_nothing_through_protocol(node_runner, fake_gh) -> None:
    graph, client = node_runner
    builder = add(graph, client, "IssueBuilder", parameters={"DRAFT": "The export button does nothing"})
    assert action(graph, client, builder, "FILE_ISSUE") is None
    result = wait_snapshot(client, graph, builder, lambda s: s.state.get("note") == "unplugged")
    assert result.state["note"] == "unplugged"
    assert not [call for call in fake_gh.calls if call[0] == "POST"]


def test_issue_selector_sets_label_and_polls_through_protocol(node_runner, fake_gh) -> None:
    graph, client = node_runner
    fake_gh.add_issue(7, "Needs triage", labels=("triage",))
    fake_gh.labels.append("triage")
    repo = add(graph, client, "GhAccessNode", parameters={"GIT_URL": "https://github.com/acme/widgets"})
    intake = add(graph, client, "IssueSelector")
    connect(graph, client, repo, "repo", intake, "repo", "repo")
    assert action(graph, client, intake, "CHANGE_TARGET_LABEL", {"label": "triage"}) is True
    assert action(graph, client, intake, "POLL_REMOTE") is None
    wait_snapshot(client, graph, intake, lambda s: "1 triage issue" in json.dumps(s.state))
    assert [item["id"] for item in action(graph, client, intake, "LIST_TICKETS")] == ["7"]
    assert wait_snapshot(client, graph, intake, lambda s: s.parameters.get("ISSUE_LABEL") == "triage")
    assert action(graph, client, intake, "SEND_TICKETS", {"ticket_id": "7"}) is False
    assert action(graph, client, intake, "SEND_TICKETS", {"ticket_id": "999"}) is False


def test_branch_selector_filters_pulls_and_publishes_branch(node_runner, fake_gh) -> None:
    graph, client = node_runner
    fake_gh.branches = ["main", "feature/exporter"]
    fake_gh.add_pull_request(31, title="Add the exporter", head="feature/exporter", mergeable=True)
    repo = add(graph, client, "GhAccessNode", parameters={"GIT_URL": "https://github.com/acme/widgets"})
    board = add(graph, client, "BranchSelector")
    connect(graph, client, repo, "repo", board, "repo", "repo")
    assert action(graph, client, board, "SET_GREEN_BOX", {"value": True}) is False
    assert action(graph, client, board, "SET_PR_BOX", {"value": True}) is True
    assert action(graph, client, board, "SET_GREEN_BOX", {"value": True}) is True
    wait_snapshot(client, graph, board, lambda s: s.parameters.get("PR") == "1" and s.parameters.get("GREEN") == "1")
    assert action(graph, client, board, "POLL_REMOTE") is None
    wait_snapshot(client, graph, board, lambda s: [t["id"] for t in s.state.get("tickets", [])] == ["feature/exporter"])
    listed = action(graph, client, board, "LIST_TICKETS")[0]
    assert listed["branch"] == "feature/exporter"
    assert listed["pr"] == 31 and listed["mergeable"] is True
    assert action(graph, client, board, "SEND_TICKETS", {"ticket_id": "main"}) is False
    assert action(graph, client, board, "SEND_TICKETS", {"ticket_id": "feature/exporter"}) is True
    wait_snapshot(client, graph, board, lambda s: s.outputs.get("target") == "feature/exporter")


def test_folder_broadcasts_only_a_grant_name(node_runner, monkeypatch, tmp_path) -> None:
    graph, client = node_runner
    notes = tmp_path / "notes"
    notes.mkdir()
    monkeypatch.setenv("SAMDESK_FOLDERS", json.dumps({"notes": str(notes)}))
    folder = add(graph, client, "Folder")
    assert action(graph, client, folder, "LIST_FOLDERS") == [{"name": "notes", "writable": False}]
    assert action(graph, client, folder, "SET_FOLDER", {"name": "notes"}) is None
    wait_snapshot(client, graph, folder, lambda s: s.parameters.get("FOLDER") == "notes")
    assert str(notes) not in json.dumps(snapshot(client, graph, folder).state)


def test_remote_factory_selects_a_machine_in_fenced_redis(node_runner) -> None:
    from samdesk_contracts.wire import remote as remote_wire

    graph, client = node_runner
    client.hset(remote_wire.CLOUDMACHINES_KEY, "names", json.dumps(["bench-mac", "lab-pc"]))
    factory = add(graph, client, "CursorRemoteFactory")
    wait_snapshot(client, graph, factory, lambda s: s.state.get("machines") == ["bench-mac", "lab-pc"])
    assert action(graph, client, factory, "list_available_remote") == ["bench-mac", "lab-pc"]
    assert action(graph, client, factory, "select_available_remote", {"remote_id": "not-a-machine"}) is False
    assert action(graph, client, factory, "select_available_remote", {"remote_id": "lab-pc"}) is True
    assert client.hget(remote_wire.CLOUDTARGET_PREFIX + factory, "machine") == "lab-pc"
    assert action(graph, client, factory, "remove_queued_order", {"order_id": "not-queued"}) is False
    assert action(graph, client, factory, "abort_cloud_agent", {"order_id": "not-running"}) is False
    assert action(graph, client, factory, "dismiss_completed_order", {"order_id": "not-there"}) is False


def test_cursor_skill_lists_and_selects_via_runner(node_runner, fake_gh) -> None:
    from cursor_skill_app import command_for

    graph, client = node_runner
    body = "Follow the policy.\n"
    fake_gh.add_file(".cursor/skills/setup-node/SKILL.md", body)
    repo = add(graph, client, "GhAccessNode", parameters={"GIT_URL": "https://github.com/acme/widgets"})
    skill = add(graph, client, "CursorSkill")
    connect(graph, client, repo, "repo", skill, "repo", "repo")
    wait_snapshot(client, graph, skill, lambda s: s.state.get("connection") == "connected")
    assert action(graph, client, skill, "LIST_SKILLS") == ["setup-node"]
    assert action(graph, client, skill, "SELECT_SKILL", {"skill": "no-such"}) is False
    assert action(graph, client, skill, "SELECT_SKILL", {"skill": "setup-node"}) is True
    wait_snapshot(client, graph, skill, lambda s: s.parameters.get("SKILL") == "setup-node")
    assert wait_snapshot(client, graph, skill, lambda s: "command" in s.outputs).outputs["command"] == command_for("setup-node", body)


def test_gh_access_url_action_checks_fake_repo(node_runner, fake_gh) -> None:
    graph, client = node_runner
    repo = add(graph, client, "GhAccessNode")
    assert action(graph, client, repo, "get_remote_status") == "idle"
    assert action(graph, client, repo, "set_gh_url", {"url": "https://github.com/acme/widgets"}) is None
    result = wait_snapshot(client, graph, repo, lambda s: s.state.get("remote_status") == "reachable")
    assert result.parameters["GIT_URL"] == "https://github.com/acme/widgets"
    assert fake_gh.repo_views >= 1
