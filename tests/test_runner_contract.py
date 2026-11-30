"""Runner protocol v1: messages, kinds, and NodeModel. Headless. No Redis."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from samdesk_contracts.actions import ActionParam, NodeAction, PinSpec
from samdesk_contracts.runner import (
    ABSENT,
    ACTION_PREFIX,
    ADDRESSING_KINDS,
    BACKEND_STREAM,
    CONTROL_PREFIX,
    DESIGN_PREFIX,
    ERR_ACTION_RESULT,
    ERR_BAD_ARGS,
    ERR_CORRELATION_CONFLICT,
    ERR_INPUT_TAKEN,
    ERR_KIND_MISMATCH,
    ERR_TIMEOUT,
    ERR_UNKNOWN_ACTION,
    ERR_UNKNOWN_OP,
    ERROR_PREFIX,
    EVENT_PREFIX,
    HEARTBEAT_PREFIX,
    KIND_ALIAS,
    LIFECYCLE_STREAM,
    MEMBER_TYPE,
    PIN_KINDS,
    PROTOCOL_VERSION,
    REPLY_PREFIX,
    RUNNER_LOGGER,
    REDIS_DOWN_LOG,
    SEAT_ON,
    STATE_PREFIX,
    UNCHANGED_WIRE,
    ActionRequest,
    BackendRequest,
    ControlCommand,
    DesignCommand,
    GraphSnapshot,
    LifecycleCommand,
    MemberSnapshot,
    ModelSpec,
    NodeModel,
    ReplyMemory,
    RunnerEvent,
    RunnerFault,
    RunnerHeartbeat,
    RunnerProtocolError,
    RunnerReply,
    action_result,
    apply_running,
    block_ms,
    bus_class,
    canonical_kind,
    canonical_request,
    check_bus_value,
    classify_connect,
    connection_record,
    design_stream,
    factory_member_unsettled,
    kinds_compatible,
    member_record,
    new_correlation_id,
    parse_running_document,
    reply_stream,
    runner_log_stem,
    running_document,
    seat_connection,
    seat_pin_name,
    state_envelope,
    state_key,
    tag_prefix,
    timed_out,
    utc_now,
    without_member,
)
from samdesk_contracts.wire.cloud import (
    CLOUDFINISHED_STREAM,
    CLOUDRUN_PREFIX,
    CLOUDSETTLED_PREFIX,
    CLOUDSETTLED_SEQ,
)
from samdesk_contracts.wire.remote import (
    CLOUDMACHINES_KEY,
    CLOUDQUEUE_PREFIX,
    CLOUDTARGET_PREFIX,
    REMOTERUN_PREFIX,
)
from samdesk_contracts.wire.work import WORK_CHANNEL_PREFIX, WORK_PREFIX

ROOT = Path(__file__).resolve().parents[1]
WHEN = "2026-11-30T15:00:00+00:00"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def cid() -> str:
    return new_correlation_id()


def round_trip(message):
    again = type(message).parse(message.fields())
    assert again == message
    assert again.fields() == message.fields()
    return again


def test_version_and_names() -> None:
    assert PROTOCOL_VERSION == "1"
    correlation = new_correlation_id()
    assert reply_stream(correlation) == f"{REPLY_PREFIX}{correlation}"
    assert design_stream("ark") == "RUNNER:DESIGN:ark"
    assert state_key("ark") == "RUNNER:STATE:ark"
    assert state_key("ark", "member-1") == "RUNNER:STATE:ark:member-1"
    assert runner_log_stem("ark") == "runner-ark"
    assert tag_prefix("member-1") == "samdesk::member-1"
    assert RUNNER_LOGGER == "samdesk.runner"
    assert REDIS_DOWN_LOG == "Redis down"
    assert utc_now().endswith("+00:00")
    assert block_ms(30) == 30_000
    with pytest.raises(RunnerProtocolError):
        block_ms(0)
    with pytest.raises(RunnerProtocolError):
        state_key("a:b")
    with pytest.raises(RunnerProtocolError):
        state_key("a..b", "member-1")


def test_lifecycle_control_and_backend_round_trip() -> None:
    correlation = cid()
    for op in ("start", "stop", "reload"):
        round_trip(LifecycleCommand(op=op, graph="ark", correlation_id=correlation))
    for op in ("reload", "stop"):
        round_trip(ControlCommand(op=op, graph="ark", correlation_id=correlation))
    launch = BackendRequest(
        op="launch",
        graph="ark",
        correlation_id=correlation,
        member_id="member-1",
        node_endpoint="CursorCloudFactory",
        parameters={"MAX_DEPTH": "2"},
    )
    assert launch.fields()["unique_id"] == ""
    assert launch.fields()["parameters"] == '{"MAX_DEPTH": "2"}'
    assert launch.fields()["reply_to"] == reply_stream(correlation)
    round_trip(launch)
    empty = BackendRequest(
        op="launch",
        graph="ark",
        correlation_id=correlation,
        member_id="member-1",
        node_endpoint="Pulse",
    )
    assert empty.fields()["parameters"] == ""
    round_trip(empty)
    stop = BackendRequest(
        op="stop",
        graph="ark",
        correlation_id=correlation,
        member_id="member-1",
        node_endpoint="Pulse",
        unique_id=correlation,
    )
    round_trip(stop)
    with pytest.raises(RunnerProtocolError):
        BackendRequest(
            op="launch",
            graph="ark",
            correlation_id=correlation,
            member_id="member-1",
            node_endpoint="Pulse",
            unique_id=correlation,
        )
    with pytest.raises(RunnerProtocolError):
        BackendRequest(
            op="stop",
            graph="ark",
            correlation_id=correlation,
            member_id="member-1",
            node_endpoint="Pulse",
        )
    with pytest.raises(RunnerProtocolError):
        BackendRequest(
            op="launch",
            graph="ark",
            correlation_id=correlation,
            member_id="member-1",
            node_endpoint="Pulse",
            parameters={"max_depth": "2"},
        )
    with pytest.raises(RunnerProtocolError):
        ControlCommand(op="start", graph="ark", correlation_id=correlation)


def test_bad_version_unknown_op_and_reply_to() -> None:
    command = LifecycleCommand(op="start", graph="ark", correlation_id=cid())
    fields = command.fields()
    fields["v"] = "2"
    with pytest.raises(RunnerProtocolError):
        LifecycleCommand.parse(fields)
    fields = command.fields()
    fields["op"] = "dance"
    with pytest.raises(RunnerProtocolError) as caught:
        LifecycleCommand.parse(fields)
    assert caught.value.code == ERR_UNKNOWN_OP
    fields = command.fields()
    fields["reply_to"] = "RUNNER:REPLY:someone-else"
    with pytest.raises(RunnerProtocolError):
        LifecycleCommand.parse(fields)
    fields = command.fields()
    fields["note"] = "later"
    assert LifecycleCommand.parse(fields) == command
    assert "note" in canonical_request(fields)


def test_reply_absent_null_and_timeout() -> None:
    correlation = cid()
    ok = RunnerReply(
        correlation_id=correlation,
        graph="ark",
        op="launch",
        ok=True,
        result={"unique_id": correlation, "kept": False},
    )
    round_trip(ok)
    nothing = RunnerReply(correlation_id=correlation, graph="ark", op="stop", ok=True)
    assert nothing.result is ABSENT
    assert nothing.fields()["result"] == ""
    round_trip(nothing)
    null = RunnerReply(
        correlation_id=correlation, graph="ark", op="call", ok=True, result=None
    )
    assert null.fields()["result"] == "null"
    round_trip(null)
    failed = timed_out("ark", "start", correlation)
    assert failed.ok is False
    assert failed.error == ERR_TIMEOUT
    assert failed.detail == "no reply before the deadline"
    round_trip(failed)
    with pytest.raises(RunnerProtocolError):
        RunnerReply(correlation_id=correlation, graph="ark", op="start", ok=True, error="timeout")


def test_every_design_op_round_trips() -> None:
    correlation = cid()
    commands = [
        DesignCommand(
            op="add_member",
            graph="ark",
            correlation_id=correlation,
            member_id="member-1",
            node_name="Pulse",
            nickname="a  b",
            parameters={"MAX_DEPTH": "2"},
            position=(10, 20),
            width=160,
            height=120,
        ),
        DesignCommand(
            op="remove_member",
            graph="ark",
            correlation_id=correlation,
            member_id="member-1",
        ),
        DesignCommand(
            op="connect",
            graph="ark",
            correlation_id=correlation,
            src_member="member-1",
            src_pin="where",
            dst_member="member-2",
            dst_pin="task",
            kind="where",
        ),
        DesignCommand(
            op="disconnect",
            graph="ark",
            correlation_id=correlation,
            src_member="member-1",
            src_pin="out",
            dst_member="member-2",
            dst_pin="in",
        ),
        DesignCommand(
            op="set_parameters",
            graph="ark",
            correlation_id=correlation,
            member_id="member-1",
            parameters={},
        ),
        DesignCommand(
            op="place",
            graph="ark",
            correlation_id=correlation,
            member_id="member-1",
            position=(1, 2),
            width=180,
        ),
        DesignCommand(op="save", graph="ark", correlation_id=correlation),
    ]
    for command in commands:
        round_trip(command)
    connect = commands[2]
    assert connect.kind == "task"
    assert connect.fields()["kind"] == "task"
    assert connect.src_pin == "where"
    cleared = commands[4]
    assert cleared.fields()["parameters"] == "{}"
    with pytest.raises(RunnerProtocolError):
        DesignCommand(
            op="set_parameters",
            graph="ark",
            correlation_id=correlation,
            member_id="member-1",
        )
    with pytest.raises(RunnerProtocolError):
        DesignCommand(
            op="connect",
            graph="ark",
            correlation_id=correlation,
            src_member="member-1",
            src_pin="out",
            dst_member="member-2",
            dst_pin="in",
        )
    with pytest.raises(RunnerProtocolError):
        DesignCommand(
            op="add_member",
            graph="ark",
            correlation_id=correlation,
            member_id="member-1",
            node_name="Pulse",
            kind="task",
        )


def test_action_state_event_heartbeat_and_fault() -> None:
    correlation = cid()
    action = ActionRequest(
        graph="ark",
        correlation_id=correlation,
        member_id="member-1",
        action="LIST_TICKETS",
        args={"limit": "2"},
    )
    assert action.fields()["op"] == "call"
    round_trip(action)
    with pytest.raises(RunnerProtocolError):
        ActionRequest(
            graph="ark",
            correlation_id=correlation,
            member_id="member-1",
            action="LIST_TICKETS",
            args=[],
        )

    graph = GraphSnapshot(
        graph="ark",
        status="running",
        updated_at=WHEN,
        members=("member-1", "member-2"),
        pid="4242",
    )
    round_trip(graph)
    round_trip(
        GraphSnapshot(graph="ark", status="stopped", updated_at=WHEN, detail="operator stop")
    )
    with pytest.raises(RunnerProtocolError):
        GraphSnapshot(graph="ark", status="running", updated_at=WHEN)

    envelope = state_envelope(
        {"depth": 2, "open": True},
        {"branch": "dev"},
        {"go": WHEN},
    )
    member = MemberSnapshot(
        graph="ark",
        member_id="member-1",
        node_name="Pulse",
        updated_at=WHEN,
        state=envelope,
        parameters={"MAX_DEPTH": "2"},
        nickname="Pulse",
    )
    round_trip(member)
    assert member.model_state == {"depth": 2, "open": True}
    assert member.outputs == {"branch": "dev"}
    assert member.when == {"go": WHEN}
    assert member.fields()["parameters"] == '{"MAX_DEPTH": "2"}'
    with pytest.raises(RunnerProtocolError):
        state_envelope({}, {"branch": "dev"}, {"go": "yesterday"})
    with pytest.raises(RunnerProtocolError):
        from samdesk_contracts.runner import dumps

        dumps(float("nan"))

    for kind, pin, payload in (
        ("state", "", {"updated_at": WHEN}),
        ("value", "branch", {"pin": "branch"}),
        ("when", "go", {"pin": "go"}),
        ("address", "order", {"pin": "order", "order_id": correlation, "input_id": "member-2"}),
        ("error", "", {"code": "model_error", "detail": "boom"}),
        ("lifecycle", "", {"status": "running"}),
    ):
        round_trip(
            RunnerEvent(
                graph="ark",
                kind=kind,
                at=WHEN,
                member_id="member-1" if kind != "lifecycle" else "",
                pin=pin,
                payload=payload,
            )
        )
    with pytest.raises(RunnerProtocolError):
        RunnerEvent(
            graph="ark",
            kind="value",
            at=WHEN,
            member_id="member-1",
            pin="branch",
            payload={"pin": "branch", "value": "dev"},
        )

    round_trip(RunnerHeartbeat(graph="ark", status="starting", beat_at=WHEN))
    round_trip(RunnerHeartbeat(graph="ark", status="running", beat_at=WHEN, pid="7"))
    with pytest.raises(RunnerProtocolError):
        RunnerHeartbeat(graph="ark", status="running", beat_at=WHEN)
    with pytest.raises(RunnerProtocolError):
        RunnerHeartbeat(graph="ark", status="stopped", beat_at=WHEN, pid="7")

    fault = RunnerFault(
        graph="ark",
        code="future_code",
        detail="a\nb",
        at=WHEN,
        member_id="member-1",
        correlation_id=correlation,
    )
    assert fault.detail == "a b"
    round_trip(fault)
    with pytest.raises(RunnerProtocolError):
        RunnerFault(graph="ark", code="redis is down", detail="no", at=WHEN)


def test_reply_memory_replays_and_expires() -> None:
    clock = Clock()
    memory = ReplyMemory(ttl=120, clock=clock)
    command = LifecycleCommand(op="start", graph="ark", correlation_id=cid())
    fields = command.fields()
    assert memory.begin(command.correlation_id, fields).action == "run"
    assert memory.begin(command.correlation_id, fields).action == "wait"
    reply = RunnerReply(
        correlation_id=command.correlation_id, graph="ark", op="start", ok=True, result={"kept": True}
    )
    memory.finish(command.correlation_id, reply)
    replay = memory.begin(command.correlation_id, fields)
    assert replay.action == "replay"
    assert replay.reply == reply
    other = dict(fields)
    other["note"] = "different"
    with pytest.raises(RunnerProtocolError) as caught:
        memory.begin(command.correlation_id, other)
    assert caught.value.code == ERR_CORRELATION_CONFLICT
    clock.now = 100
    assert memory.begin(command.correlation_id, fields).action == "replay"
    clock.now = 121
    assert memory.begin(command.correlation_id, fields).action == "run"


def test_reply_memory_forgets_an_inflight_row() -> None:
    clock = Clock()
    memory = ReplyMemory(ttl=120, clock=clock)
    command = LifecycleCommand(op="stop", graph="ark", correlation_id=cid())
    memory.begin(command.correlation_id, command.fields())
    clock.now = 121
    reply = RunnerReply(
        correlation_id=command.correlation_id, graph="ark", op="stop", ok=True
    )
    with pytest.raises(RunnerProtocolError):
        memory.finish(command.correlation_id, reply)
    assert memory.begin(command.correlation_id, command.fields()).action == "run"


def test_graph_file_helpers_keep_the_saved_shape() -> None:
    record = member_record(
        member_id="member-1",
        node_name="Pulse",
        nickname="",
        parameters={"MAX_DEPTH": "2"},
        position=(3, 4),
        width=160,
        height=120,
        data={"kept": True},
    )
    assert set(record) == {
        "member_id",
        "type",
        "nickname",
        "node_name",
        "position",
        "parameters",
        "data",
    }
    assert record["type"] == MEMBER_TYPE == "samdesk"
    assert record["nickname"] == "Pulse"
    assert record["data"]["node_name"] == "Pulse"
    assert record["data"]["kept"] is True
    cable = connection_record("member-1", "where", "member-2", "task", "where")
    assert cable == {
        "src": {"member_id": "member-1", "name": "where", "role": "out"},
        "dst": {"member_id": "member-2", "name": "task", "role": "in"},
        "kind": "task",
    }
    seated = seat_connection(
        cable,
        {"task": "task"},
        {"task": "task"},
    )
    assert seated["src"]["name"] == "task"
    assert seated["kind"] == "task"
    exact = seat_connection(
        cable,
        {"where": "task", "task": "task"},
        {"task": "task"},
    )
    assert exact["src"]["name"] == "where"
    assert seat_pin_name("where", {"task"}) == "task"
    assert seat_pin_name("where", {"where", "task"}) == "where"
    stored = [seated]
    assert classify_connect(stored, "member-1", "task", "member-2", "task") == "present"
    with pytest.raises(RunnerProtocolError) as caught:
        classify_connect(stored, "member-9", "task", "member-2", "task")
    assert caught.value.code == ERR_INPUT_TAKEN
    assert classify_connect(stored, "member-1", "task", "member-3", "task") == "added"
    with pytest.raises(RunnerProtocolError) as caught:
        seat_connection(cable, {"task": "signal"}, {"task": "task"})
    assert caught.value.code == ERR_KIND_MISMATCH

    document = {
        "members": {"member-1": record, "member-2": {"member_id": "member-2"}},
        "connections": [cable, connection_record("member-2", "out", "member-3", "in", "signal")],
    }
    left = without_member(document, "member-1")
    assert "member-1" not in left["members"]
    assert left["connections"] == [
        connection_record("member-2", "out", "member-3", "in", "signal")
    ]


def test_running_set() -> None:
    assert running_document(["ark", "ark", "lab"]) == {"graphs": ["ark", "lab"]}
    assert parse_running_document({"graphs": ["ark"]}) == ("ark",)
    assert apply_running(["ark"], "start", "lab") == ("ark", "lab")
    assert apply_running(["ark", "lab"], "start", "ark") == ("ark", "lab")
    assert apply_running(["ark", "lab"], "stop", "ark") == ("lab",)
    assert apply_running(["ark"], "reload", "ark") == ("ark",)
    assert apply_running([], "stop", "ark") == ()


def test_kinds_match_the_ui_and_the_wire_keys_stay() -> None:
    from samdesk_ui.cables import (
        ADDRESSING_KINDS as ui_addressing,
        PIN_KINDS as ui_kinds,
        kinds_compatible as ui_compatible,
    )

    assert ui_kinds is PIN_KINDS
    assert ui_addressing is ADDRESSING_KINDS
    for src in PIN_KINDS:
        for dst in PIN_KINDS:
            assert kinds_compatible(src, dst) is (src == dst)
            assert ui_compatible({"kind": src}, {"kind": dst}) is (src == dst)
    assert kinds_compatible("where", "task") is False
    assert canonical_kind("where") == "task"
    assert bus_class("where") == "address"
    assert bus_class("wildcard") == "when"
    assert bus_class("gh") == "value"
    assert check_bus_value("gate", 1) == 1.0
    with pytest.raises(RunnerProtocolError):
        check_bus_value("gate", True)
    assert check_bus_value("color", (1, 2, 3)) == [1.0, 2.0, 3.0]
    assert check_bus_value("folder", "notes") == "notes"
    with pytest.raises(RunnerProtocolError):
        check_bus_value("folder", "/tmp")
    packet = check_bus_value(
        "json", {"event": "pull_request", "delivery": "opened", "body": {"n": 1}}
    )
    assert packet["body"] == {"n": 1}
    with pytest.raises(RunnerProtocolError):
        check_bus_value("when", 1)

    by_name = {item.name: item for item in UNCHANGED_WIRE}
    assert by_name["WORK"].key == WORK_PREFIX == "WORK:"
    assert by_name["WORK channel"].key == WORK_CHANNEL_PREFIX == "WORK:"
    assert by_name["WORK channel"].redis_type == "pubsub"
    assert by_name["CLOUDFINISHED"].key == CLOUDFINISHED_STREAM == "CLOUDFINISHED"
    assert by_name["CLOUDRUN"].key == CLOUDRUN_PREFIX == "CLOUDRUN:"
    assert by_name["CLOUDSETTLED"].key == CLOUDSETTLED_PREFIX == "CLOUDSETTLED:"
    assert by_name["CLOUDSETTLED_SEQ"].key == CLOUDSETTLED_SEQ
    assert by_name["REMOTERUN"].key == REMOTERUN_PREFIX == "REMOTERUN:"
    assert by_name["CLOUDMACHINES"].key == CLOUDMACHINES_KEY == "CLOUDMACHINES"
    assert by_name["CLOUDTARGET"].key == CLOUDTARGET_PREFIX == "CLOUDTARGET:"
    assert by_name["CLOUDQUEUE"].key == CLOUDQUEUE_PREFIX == "CLOUDQUEUE:"


def test_saved_graphs_use_kinds_this_protocol_accepts() -> None:
    paths = list((ROOT / "graphs").glob("*.json"))
    paths += list((ROOT / "graphs" / "modules").glob("*.json"))
    assert paths
    for path in paths:
        document = json.loads(path.read_text(encoding="utf-8"))
        for connection in document.get("connections") or []:
            assert canonical_kind(connection["kind"]) in PIN_KINDS


def test_seat_map_and_kind_aliases_match_the_loaders() -> None:
    canvas = _assigned_dict(ROOT / "source/canvas/samdesk_canvas/board/cables.py", "_SEAT_ON")
    mcp = _assigned_dict(ROOT / "source/engine/samdesk_engine/mcp/workspace.py", "_SEATS_ON")
    assert canvas == mcp == dict(SEAT_ON)
    source = (ROOT / "source/canvas/samdesk_canvas/board/graph_model.py").read_text(encoding="utf-8")
    start = source.index("def _read_connection(")
    body = source[start : source.index("\ndef _read_connection_end(")]
    alias: dict[str, str] = {}
    for group, dest in re.findall(
        r'if kind_text in \{([^}]+)\}:\n\s+kind_text = "(\w+)"', body
    ):
        for name in re.findall(r'"(\w+)"', group):
            alias[name] = dest
    for name, dest in re.findall(r'if kind_text == "(\w+)":\n\s+kind_text = "(\w+)"', body):
        alias[name] = dest
    assert alias == KIND_ALIAS
    member = (ROOT / "source/canvas/samdesk_canvas/board/samdesk_member.py").read_text(encoding="utf-8")
    assert 'TYPE_DISCRIMINATOR = "samdesk"' in member


def test_protocol_doc_names_every_key() -> None:
    text = (ROOT / "source/contracts/redis/runner.md").read_text(encoding="utf-8")
    for key in (
        LIFECYCLE_STREAM,
        BACKEND_STREAM,
        DESIGN_PREFIX,
        ACTION_PREFIX,
        CONTROL_PREFIX,
        REPLY_PREFIX,
        STATE_PREFIX,
        EVENT_PREFIX,
        ERROR_PREFIX,
        HEARTBEAT_PREFIX,
    ):
        assert key in text
    for item in UNCHANGED_WIRE:
        assert item.key in text
    assert "does not install Redis ACLs" in text
    assert "does not turn on Redis persistence" in text
    assert not (ROOT / "source/contracts/redis/__init__.py").exists()


def test_unsettled_factory_work() -> None:
    work = {"input_id": "member-1", "graph": "ark"}
    assert factory_member_unsettled(
        member_id="member-1",
        graph="ark",
        queue=["order-1"],
        runs=[],
        work_by_order={},
    )
    assert factory_member_unsettled(
        member_id="member-1",
        graph="ark",
        queue=[],
        runs=[{"status": "running", "order_id": "order-1"}],
        work_by_order={"order-1": work},
    )
    assert factory_member_unsettled(
        member_id="member-1",
        graph="ark",
        queue=[],
        runs=[{"status": "error", "cancel_pending": "1", "order_id": "order-1"}],
        work_by_order={"order-1": {"input_id": "member-1", "graph": ""}},
    )
    assert not factory_member_unsettled(
        member_id="member-1",
        graph="ark",
        queue=["  "],
        runs=[{"status": "running", "order_id": "order-1"}],
        work_by_order={},
    )
    assert not factory_member_unsettled(
        member_id="member-1",
        graph="ark",
        queue=[],
        runs=[{"status": "running", "order_id": "order-1"}],
        work_by_order={"order-1": {"input_id": "member-1", "graph": "lab"}},
    )
    assert not factory_member_unsettled(
        member_id="member-1",
        graph="ark",
        queue=[],
        runs=[{"status": "error", "order_id": "order-1"}],
        work_by_order={"order-1": work},
    )


class _Bus:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def deliver_value(self, member_id, pin, value) -> None:
        self.calls.append(("value", member_id, pin, value))

    def deliver_when(self, member_id, pin) -> None:
        self.calls.append(("when", member_id, pin))

    def deliver_address(self, member_id, pin, fields) -> None:
        self.calls.append(("address", member_id, pin, dict(fields)))

    def deliver_json(self, member_id, pin, packet) -> None:
        self.calls.append(("json", member_id, pin, dict(packet)))


def _listed(prefix: str, limit: str) -> dict[str, str]:
    return {"tag": prefix, "limit": limit}


class _Pulse(NodeModel):
    node_name = "Pulse"
    pins = (
        PinSpec("level", "signal", "out"),
        PinSpec("go", "when", "out"),
        PinSpec("order", "work_order", "out"),
        PinSpec("packet", "json", "out"),
    )
    parameter_names = ("MAX_DEPTH",)
    actions = (
        NodeAction(
            name="LIST_TICKETS",
            fn=_listed,
            summary="List the tickets this member can see.",
            params=(ActionParam("limit", "str", "How many."),),
        ),
    )


def test_node_model_emits_invokes_and_restores() -> None:
    model = _Pulse("member-1", {"MAX_DEPTH": "2", "OTHER": "x"})
    assert model.read_parameters() == {"MAX_DEPTH": "2"}
    copied = model.read_parameters()
    copied["MAX_DEPTH"] = "9"
    assert model.read_parameters()["MAX_DEPTH"] == "2"
    assert model.state() == {}
    model.restore({"ignored": True})
    with pytest.raises(RunnerProtocolError):
        model.restore(["no"])
    with pytest.raises(RunnerProtocolError, match="no bus"):
        model.emit_value("level", 1)

    bus = _Bus()
    model.bind_bus(bus)
    assert model.emit_value("level", 1) == 1.0
    model.emit_when("go")
    sent = model.emit_address("order", {"repo": "SamDesk", "issue": 12})
    assert sent["issue"] == 12
    packet = model.emit_json("packet", {"event": "pull_request", "delivery": "opened", "body": {}})
    assert packet["event"] == "pull_request"
    assert [call[0] for call in bus.calls] == ["value", "when", "address", "json"]
    with pytest.raises(RunnerProtocolError) as caught:
        model.emit_when("level")
    assert caught.value.code == ERR_KIND_MISMATCH
    with pytest.raises(RunnerProtocolError):
        model.emit_value("missing", 1)

    result = model.invoke("list_tickets", {"limit": "2"})
    assert result == {"tag": "samdesk::member-1", "limit": "2"}
    assert action_result(result) == result
    with pytest.raises(RunnerProtocolError) as caught:
        model.invoke("nope", {})
    assert caught.value.code == ERR_UNKNOWN_ACTION
    with pytest.raises(RunnerProtocolError) as caught:
        model.invoke("LIST_TICKETS", {})
    assert caught.value.code == ERR_BAD_ARGS
    with pytest.raises(RunnerProtocolError) as caught:
        action_result({1})
    assert caught.value.code == ERR_ACTION_RESULT
    model.tick(0.1)
    model.on_value("level", 1.0)
    model.on_when("go")
    model.on_address("order", {})
    model.on_json("packet", packet)


def test_model_spec_rejects_a_legacy_kind_and_a_repeated_action() -> None:
    def build(member_id: str, parameters=None) -> NodeModel:
        return NodeModel(member_id, parameters)

    spec = ModelSpec(
        name="Pulse",
        model=build,
        pins=(PinSpec("level", "signal", "out"),),
        parameter_names=("MAX_DEPTH",),
        backends=("Pulse",),
        summary="A clock.",
    )
    assert spec.wants_tick is False
    built = spec.model("member-1", None)
    assert isinstance(built, NodeModel)
    with pytest.raises(RunnerProtocolError):
        ModelSpec(name="Pulse", model=build, pins=(PinSpec("task", "where", "out"),))
    action = NodeAction(name="LIST", fn=_listed, summary="List.")
    with pytest.raises(RunnerProtocolError):
        ModelSpec(name="Pulse", model=build, actions=(action, action))
    with pytest.raises(RunnerProtocolError):
        ModelSpec(name="Pulse", model=build, parameter_names=("max_depth",))


def _assigned_dict(path: Path, name: str) -> dict:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == name:
                value = ast.literal_eval(node.value)
                assert isinstance(value, dict)
                return value
    raise AssertionError(f"{name} is not assigned in {path}")
