"""Headless contract for the graph-runner protocol and the node model.

No Redis and no display. Builders and parsers are the messages in
``source/contracts/redis/runner.md``. Cable kinds are the same objects the
canvas draws.
"""

from __future__ import annotations

import json

import pytest
from samdesk_contracts.actions import ActionError, ActionParam, NodeAction, PinSpec
from samdesk_contracts.node_runtime import HEARTBEAT_INTERVAL_SEC, HEARTBEAT_TTL_SEC
from samdesk_contracts.runner import (
    ACTION_PREFIX,
    ADDRESSING_KINDS,
    CONTROL_PREFIX,
    DEFAULT_ACTION_TIMEOUT_MS,
    DEFAULT_LIFECYCLE_TIMEOUT_MS,
    DESIGN_PREFIX,
    ERROR_CODES,
    LIFECYCLE_REPLY_STREAM,
    LIFECYCLE_STREAM,
    MAX_TIMEOUT_MS,
    PIN_KINDS,
    PROTOCOL_VERSION,
    RUNNER_GROUP,
    RUNNER_HEARTBEAT_INTERVAL_SEC,
    RUNNER_HEARTBEAT_TTL_SEC,
    RUNNER_STREAM_MAXLEN,
    SUPERVISOR_GROUP,
    ActionReply,
    BackendReply,
    ControlReply,
    DesignReply,
    GraphSnapshot,
    Heartbeat,
    LifecycleReply,
    MemberSnapshot,
    ModelBus,
    NodeModel,
    ProtocolError,
    RunnerEvent,
    action_command,
    action_stream,
    add_member_command,
    address_channel,
    backend_command,
    bus_class,
    canonical_kind,
    connect_command,
    control_command,
    control_stream,
    deadline_ms,
    design_stream,
    disconnect_command,
    kinds_compatible,
    lifecycle_command,
    member_is_unsettled,
    new_correlation_id,
    parse_running_set,
    publishable_state,
    remove_member_command,
    reply_in_time,
    require_graph,
    resolve_pin_name,
    run_is_live,
    running_set_document,
    save_command,
    set_parameters_command,
    spec_from_model,
    unattributable_live_order_ids,
    validate_pin_value,
    view_state,
)
from samdesk_contracts.runner.errors import ProtocolError as ProtocolErrorDirect
from samdesk_contracts.runner.protocol import require_timeout
from samdesk_contracts.wire.work import work_channel

CID = "abcdef0123456789"
TS = "2026-11-25T18:00:00Z"
GRAPH = "mcp-demo"
MEMBER = "td-1"


def _roundtrip(message):
    parsed = type(message).parse(message.fields())
    assert parsed == message
    return parsed


def test_protocol_version_and_separate_streams() -> None:
    assert PROTOCOL_VERSION == "1"
    assert RUNNER_STREAM_MAXLEN == 10_000
    assert SUPERVISOR_GROUP == "supervisor"
    assert RUNNER_GROUP == "runner"
    assert RUNNER_HEARTBEAT_INTERVAL_SEC == HEARTBEAT_INTERVAL_SEC == 5.0
    assert RUNNER_HEARTBEAT_TTL_SEC == HEARTBEAT_TTL_SEC == 15
    streams = {
        LIFECYCLE_STREAM,
        LIFECYCLE_REPLY_STREAM,
        control_stream(GRAPH),
        design_stream(GRAPH),
        action_stream(GRAPH),
    }
    assert len(streams) == 5
    assert LIFECYCLE_STREAM.startswith("RUNNER:LIFECYCLE")
    assert design_stream(GRAPH) == f"{DESIGN_PREFIX}{GRAPH}"
    assert action_stream(GRAPH) == f"{ACTION_PREFIX}{GRAPH}"
    assert control_stream(GRAPH) == f"{CONTROL_PREFIX}{GRAPH}"


def test_correlation_timeout_and_graph_names() -> None:
    assert len(new_correlation_id()) == 32
    assert deadline_ms(1_000, 10) == 1_010
    assert reply_in_time(1_000, 1_000) is True
    assert reply_in_time(1_000, 1_001) is False
    assert require_graph("game") == "game"
    assert require_graph("mcp-demo") == "mcp-demo"
    with pytest.raises(ProtocolError, match="graph name"):
        require_graph("game:one")
    with pytest.raises(ProtocolError, match="8..64"):
        lifecycle_command("start", "game", correlation_id="short")
    # A builder treats 0 as "use the default". A parser still rejects it.
    with pytest.raises(ProtocolError):
        require_timeout(0)
    for bad in (MAX_TIMEOUT_MS + 1, True, "010", "nope"):
        with pytest.raises(ProtocolError):
            lifecycle_command("start", "game", correlation_id=CID, timeout_ms=bad)  # type: ignore[arg-type]


def test_lifecycle_control_and_replies_roundtrip() -> None:
    start = lifecycle_command("start", GRAPH, correlation_id=CID, timeout_ms=10)
    assert start.timeout_ms == 10
    _roundtrip(start)
    assert lifecycle_command("stop", "game").timeout_ms == DEFAULT_LIFECYCLE_TIMEOUT_MS
    started = LifecycleReply(
        CID, True, "start", GRAPH, "started", pid="42"
    )
    _roundtrip(started)
    _roundtrip(
        LifecycleReply(
            CID, True, "start", GRAPH, "already_running", pid="42", reason="already_running"
        )
    )
    _roundtrip(LifecycleReply(CID, True, "stop", GRAPH, "stopped", reason="already_stopped"))
    _roundtrip(LifecycleReply(CID, True, "reload", GRAPH, "reloaded", pid="7"))
    failed = LifecycleReply(
        CID, False, "reload", GRAPH, "rejected", error_code="not_running", error="no runner"
    )
    _roundtrip(failed)
    with pytest.raises(ProtocolError, match="empty reason"):
        LifecycleReply(CID, True, "start", GRAPH, "started", pid="1", reason="again")
    with pytest.raises(ProtocolError, match="rejected"):
        LifecycleReply(CID, False, "stop", GRAPH, "stopped", error_code="failed", error="no")

    control = control_command(GRAPH, correlation_id=CID, timeout_ms=50)
    assert control.op == "reload"
    _roundtrip(control)
    _roundtrip(ControlReply(CID, True, GRAPH, "reloaded"))
    _roundtrip(
        ControlReply(CID, False, GRAPH, "rejected", error_code="failed", error="import broke")
    )
    raw = control.fields()
    raw["extra"] = "1"
    with pytest.raises(ProtocolError, match="unknown field"):
        type(control).parse(raw)
    missing = dict(control.fields())
    del missing["v"]
    with pytest.raises(ProtocolError, match="requires v"):
        type(control).parse(missing)
    bad_version = dict(start.fields())
    bad_version["v"] = "2"
    with pytest.raises(ProtocolError, match="version"):
        type(start).parse(bad_version)
    byte_fields = {key.encode(): value.encode() for key, value in start.fields().items()}
    assert type(start).parse(byte_fields) == start


def test_backend_request_replies_and_unsettled() -> None:
    command = backend_command(
        "ensure",
        GRAPH,
        MEMBER,
        "CursorCloudFactory",
        parameters={"MODEL": "fast"},
        factory=True,
        correlation_id=CID,
        timeout_ms=20,
    )
    assert command.fields()["parameters"] != ""
    assert command.fields()["factory"] == "true"
    _roundtrip(command)
    empty = backend_command(
        "release", GRAPH, MEMBER, "Pulse", correlation_id=CID, factory=False
    )
    assert empty.fields()["parameters"] == ""
    assert empty.parse(empty.fields()).parameters == {}

    _roundtrip(
        BackendReply(
            CID, True, "ensure", GRAPH, MEMBER, "Pulse", "running", unique_id="be-1"
        )
    )
    _roundtrip(
        BackendReply(
            CID,
            True,
            "ensure",
            GRAPH,
            MEMBER,
            "Pulse",
            "running",
            unique_id="be-1",
            reason="replaced",
        )
    )
    _roundtrip(
        BackendReply(
            CID,
            True,
            "ensure",
            GRAPH,
            MEMBER,
            "Pulse",
            "kept",
            unique_id="be-1",
            reason="parameters_match",
        )
    )
    _roundtrip(
        BackendReply(
            CID,
            True,
            "ensure",
            GRAPH,
            MEMBER,
            "Pulse",
            "kept",
            unique_id="be-1",
            reason="unsettled",
        )
    )
    _roundtrip(
        BackendReply(CID, True, "release", GRAPH, MEMBER, "Pulse", "released", reason="")
    )
    _roundtrip(
        BackendReply(
            CID, True, "release", GRAPH, MEMBER, "Pulse", "released", reason="already_stopped"
        )
    )
    _roundtrip(
        BackendReply(
            CID,
            True,
            "release",
            GRAPH,
            MEMBER,
            "Pulse",
            "kept",
            unique_id="be-1",
            reason="unsettled",
        )
    )
    with pytest.raises(ProtocolError, match="true or false"):
        backend_command(
            "ensure", GRAPH, MEMBER, "Pulse", correlation_id=CID, factory="1"  # type: ignore[arg-type]
        )
    with pytest.raises(ProtocolError, match="unique_id"):
        BackendReply(CID, True, "ensure", GRAPH, MEMBER, "Pulse", "running")
    with pytest.raises(ProtocolError):
        BackendReply(CID, True, "ensure", GRAPH, MEMBER, "Pulse", "released", unique_id="be-1")
    with pytest.raises(ProtocolError):
        BackendReply(CID, False, "release", GRAPH, MEMBER, "Pulse", "rejected")

    assert run_is_live({"status": "queued"}) is True
    assert run_is_live({"status": "running"}) is True
    assert run_is_live({"status": "finished", "cancel_pending": "1"}) is True
    assert run_is_live({"status": "finished", "cancel_pending": "true"}) is True
    assert run_is_live({"status": "finished"}) is False
    with pytest.raises(ProtocolError):
        run_is_live(["nope"])  # type: ignore[arg-type]

    order = {"order_id": "ord-1", "input_id": MEMBER}
    live = {"order_id": "ord-1", "status": "running"}
    assert member_is_unsettled(queue_ids=["ord-9"]) is True
    assert member_is_unsettled(orders=[order], runs=[live]) is True
    assert member_is_unsettled(
        orders=[order], runs=[{"order_id": "ord-1", "status": "cancelled", "cancel_pending": "yes"}]
    ) is True
    assert member_is_unsettled(orders=[order], runs=[{"order_id": "ord-1", "status": "finished"}]) is False
    assert member_is_unsettled(orders=[order]) is False
    assert member_is_unsettled(runs=[{"order_id": "other", "status": "running"}]) is False
    assert unattributable_live_order_ids(
        [{"order_id": "ord-2", "status": "running"}, {"order_id": "ord-1", "status": "finished"}],
        ["ord-1"],
    ) == ("ord-2",)


def test_actions_design_state_heartbeat_and_events() -> None:
    action = action_command(
        GRAPH, MEMBER, "send_ticket", {"ticket_id": "12"}, correlation_id=CID, timeout_ms=40
    )
    assert action.timeout_ms == 40
    assert action_command(GRAPH, MEMBER, "send_ticket").timeout_ms == DEFAULT_ACTION_TIMEOUT_MS
    _roundtrip(action)
    _roundtrip(ActionReply(CID, True, GRAPH, MEMBER, "send_ticket", result={"ok": True}))
    _roundtrip(ActionReply(CID, True, GRAPH, MEMBER, "send_ticket", result=None))
    _roundtrip(
        ActionReply(
            CID, False, GRAPH, MEMBER, "send_ticket", error_code="bad_args", error="missing ticket"
        )
    )
    with pytest.raises(ProtocolError, match="result null"):
        ActionReply(CID, False, GRAPH, MEMBER, "send_ticket", result={}, error_code="failed", error="no")

    added = add_member_command(
        GRAPH,
        "Pulse",
        (10, 20),
        nickname="",
        parameters={"RATE": "1"},
        data={"width": 180, "height": 90},
        correlation_id=CID,
    )
    assert added.nickname == "Pulse"
    assert added.member_id == ""
    assert added.position == (10.0, 20.0)
    _roundtrip(added)
    _roundtrip(remove_member_command(GRAPH, MEMBER, correlation_id=CID))
    linked = connect_command(
        GRAPH,
        src_member=MEMBER,
        src_pin="whatwhy",
        dst_member="stage-1",
        dst_pin="work_order",
        kind="whatwhy",
        correlation_id=CID,
    )
    assert linked.kind == "work_order"
    _roundtrip(linked)
    _roundtrip(
        disconnect_command(
            GRAPH,
            src_member=MEMBER,
            src_pin="out",
            dst_member="stage-1",
            dst_pin="inn",
            correlation_id=CID,
        )
    )
    _roundtrip(set_parameters_command(GRAPH, MEMBER, {"MODEL": "fast"}, correlation_id=CID))
    saved = save_command(GRAPH, correlation_id=CID)
    assert set(saved.fields()) == {"v", "op", "graph", "correlation_id", "timeout_ms"}
    _roundtrip(saved)
    _roundtrip(DesignReply(CID, True, "add_member", GRAPH, member_id="new-1"))
    _roundtrip(DesignReply(CID, True, "save", GRAPH))
    with pytest.raises(ProtocolError, match="stored member"):
        DesignReply(CID, True, "add_member", GRAPH)
    with pytest.raises(ProtocolError, match="unknown cable kind"):
        connect_command(
            GRAPH,
            src_member=MEMBER,
            src_pin="a",
            dst_member="stage-1",
            dst_pin="b",
            kind="nope",
            correlation_id=CID,
        )

    snap = GraphSnapshot(
        GRAPH,
        "running",
        TS,
        TS,
        (MEMBER, "stage-1"),
        pid="9",
    )
    _roundtrip(snap)
    _roundtrip(GraphSnapshot(GRAPH, "error", TS, TS, (), error="heartbeat lost"))
    _roundtrip(GraphSnapshot(GRAPH, "stopped", TS, TS, ()))
    with pytest.raises(ProtocolError, match="pid"):
        GraphSnapshot(GRAPH, "running", TS, TS, ())
    with pytest.raises(ProtocolError, match="listed twice"):
        GraphSnapshot(GRAPH, "stopped", TS, TS, (MEMBER, MEMBER))

    member = MemberSnapshot(
        GRAPH,
        MEMBER,
        "Pulse",
        "clock",
        TS,
        {"lit": True},
        {"RATE": "1"},
        settled=False,
    )
    _roundtrip(member)
    assert member.fields()["settled"] == "false"
    _roundtrip(Heartbeat(GRAPH, "9", "running", TS))
    with pytest.raises(ProtocolError, match="status"):
        Heartbeat(GRAPH, "9", "starting", TS)

    _roundtrip(RunnerEvent(GRAPH, "state", TS, 0, payload={}))
    _roundtrip(
        RunnerEvent(GRAPH, "state", TS, 1, payload={"status": "running"})
    )
    _roundtrip(
        RunnerEvent(
            GRAPH,
            "value",
            TS,
            2,
            member_id=MEMBER,
            pin="level",
            payload={"kind": "signal", "value": 0.25},
        )
    )
    _roundtrip(
        RunnerEvent(GRAPH, "when", TS, 3, member_id=MEMBER, pin="tick", payload={})
    )
    _roundtrip(
        RunnerEvent(
            GRAPH,
            "address",
            TS,
            4,
            member_id=MEMBER,
            pin="job",
            payload={"order_id": "ord-1", "input_id": "stage-1"},
        )
    )
    _roundtrip(
        RunnerEvent(
            GRAPH,
            "error",
            TS,
            5,
            payload={"error_code": "failed", "error": "model raised"},
        )
    )
    _roundtrip(
        RunnerEvent(
            GRAPH,
            "lifecycle",
            TS,
            6,
            payload={"op": "reload", "status": "reloaded"},
            correlation_id=CID,
        )
    )
    with pytest.raises(ProtocolError, match="value kind"):
        RunnerEvent(
            GRAPH,
            "value",
            TS,
            7,
            member_id=MEMBER,
            pin="repo",
            payload={"kind": "gh", "value": "https://example.test/acme"},
        )
    with pytest.raises(ProtocolError, match="not JSON"):
        RunnerEvent(
            GRAPH,
            "value",
            TS,
            8,
            member_id=MEMBER,
            pin="level",
            payload={"kind": "signal", "value": float("nan")},
        )
    assert "redis_down" in ERROR_CODES

    text = running_set_document(["game", "game", "samdesk"])
    assert text.endswith("\n")
    assert json.loads(text) == ["game", "samdesk"]
    assert parse_running_set(text) == ("game", "samdesk")


def test_cable_kinds_match_the_canvas_and_the_work_channel() -> None:
    assert canonical_kind("why") == "why"
    assert canonical_kind(" whatwhy ") == "work_order"
    assert canonical_kind("where") == "task"
    assert canonical_kind("git") == "repo"
    assert canonical_kind("gh") == "repo"
    assert canonical_kind("wildcard") == "when"
    assert "gh" not in PIN_KINDS
    assert "why" in PIN_KINDS
    assert kinds_compatible({"kind": "repo"}, {"kind": "repo"}) is True
    assert kinds_compatible({"kind": "gh"}, {"kind": "repo"}) is False
    assert kinds_compatible({"kind": "why"}, {"kind": "work_order"}) is False
    assert bus_class("repo") == "value"
    assert bus_class("when") == "when"
    assert bus_class("work") == "address"
    assert bus_class("whatwhy") == "address"
    assert ADDRESSING_KINDS == frozenset({"work", "why", "work_order", "task"})
    assert resolve_pin_name("why", ["why", "work_order"]) == "why"
    assert resolve_pin_name("why", ["work_order"]) == "work_order"
    assert resolve_pin_name("upper", ["upper"]) == "upper"
    assert address_channel(MEMBER) == work_channel(MEMBER)
    assert address_channel(MEMBER).startswith("WORK:")

    assert validate_pin_value("signal", 1) == 1.0
    with pytest.raises(ProtocolError, match="finite"):
        validate_pin_value("signal", float("nan"))
    assert validate_pin_value("folder", "notes") == "notes"
    assert validate_pin_value("folder", "") == ""
    with pytest.raises(ProtocolError, match="grant name"):
        validate_pin_value("folder", "/tmp/notes")
    packet = validate_pin_value(
        "json", {"event": "pull_request", "delivery": "d1", "body": {"n": 1}}
    )
    assert packet["body"] == {"n": 1}
    with pytest.raises(ProtocolError, match="no value"):
        validate_pin_value("when", None)

    from samdesk_ui.cables import (
        ADDRESSING_KINDS as UI_ADDRESSING,
        PIN_KINDS as UI_KINDS,
        kinds_compatible as ui_compatible,
    )

    assert UI_KINDS is PIN_KINDS
    assert UI_ADDRESSING is ADDRESSING_KINDS
    assert ui_compatible is kinds_compatible
    assert ProtocolError is ProtocolErrorDirect


def _set_level(model: "Lamp", level: str) -> str:
    model.level = level
    return level


class Lamp(NodeModel):
    node_name = "Lamp"
    summary = "A test lamp."
    pins = (
        PinSpec("level", "signal", "in"),
        PinSpec("level", "signal", "out"),
        PinSpec("tick", "when", "out"),
        PinSpec("job", "work_order", "out"),
    )
    parameters = ("GIT_URL",)
    backends = ("Lamp",)
    actions = (
        NodeAction(
            "set_level",
            _set_level,
            "Set the level.",
            params=(ActionParam("level", "str", "brightness"),),
        ),
    )
    wants_tick = True
    factory = False

    def __init__(self, member_id: str, parameters=None) -> None:
        super().__init__(member_id, parameters)
        self.level = "0"
        self.seen: list[tuple] = []

    def state(self) -> dict:
        return {"level": self.level}

    def restore(self, state) -> None:
        self.level = str(state.get("level") or "0")

    def on_value(self, pin: str, value) -> None:
        self.seen.append(("value", pin, value))

    def on_when(self, pin: str) -> None:
        self.seen.append(("when", pin))

    def on_address(self, pin: str, fields) -> None:
        self.seen.append(("address", pin, dict(fields)))

    def tick(self, dt: float) -> None:
        self.seen.append(("tick", dt))


class _Bus(ModelBus):
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def emit_value(self, member_id: str, pin: str, value) -> None:
        self.calls.append(("value", member_id, pin, value))

    def emit_when(self, member_id: str, pin: str) -> None:
        self.calls.append(("when", member_id, pin))

    def emit_address(self, member_id: str, pin: str, fields) -> None:
        self.calls.append(("address", member_id, pin, dict(fields)))


def test_node_model_contract() -> None:
    lamp = Lamp(MEMBER, {"GIT_URL": "https://example.test/acme", "NOPE": "x"})
    assert lamp.parameter_values() == {"GIT_URL": "https://example.test/acme"}
    lamp.replace_parameters({"GIT_URL": "https://example.test/other"})
    assert lamp.parameter_values()["GIT_URL"].endswith("/other")
    lamp.restore({"level": "3"})
    assert publishable_state(lamp) == {"level": "3"}
    face = view_state(lamp)
    face["level"] = "changed"
    assert lamp.state()["level"] == "3"

    snap = MemberSnapshot(GRAPH, MEMBER, "Lamp", "", TS, lamp.state(), lamp.parameter_values())
    assert view_state(snap) == {"level": "3"}
    assert view_state(snap.fields()) == {"level": "3"}
    with pytest.raises(ProtocolError, match="view binds"):
        view_state({"level": "3"})

    with pytest.raises(ProtocolError, match="no bus bound"):
        lamp.emit_value("level", 1)
    bus = _Bus()
    lamp.bind_bus(bus)
    lamp.emit_value("level", 1)
    lamp.emit_when("tick")
    lamp.emit_address("job", {"order_id": "ord-1", "repo_url": "https://example.test/acme"})
    assert bus.calls[0] == ("value", MEMBER, "level", 1.0)
    assert bus.calls[1][0] == "when"
    assert bus.calls[2][0] == "address"
    assert bus.calls[2][3]["order_id"] == "ord-1"
    with pytest.raises(ProtocolError, match="not a value"):
        lamp.emit_value("tick", 1)
    assert lamp.perform("SET_LEVEL", {"level": "9"}) == "9"
    assert lamp.level == "9"
    with pytest.raises(ActionError, match="missing"):
        lamp.perform("set_level", {})

    spec = spec_from_model(Lamp)
    assert spec.name == "Lamp"
    assert spec.wants_tick is True
    assert spec.backends == ("Lamp",)
    assert spec.factory is False

    class Bad(NodeModel):
        node_name = "Bad"
        pins = (PinSpec("old", "gh", "out"),)

        def state(self) -> dict:
            return {}

        def restore(self, state) -> None:
            return None

    with pytest.raises(ProtocolError, match="live kind"):
        spec_from_model(Bad)
    with pytest.raises(ProtocolError, match="subclass"):
        spec_from_model(NodeModel)
