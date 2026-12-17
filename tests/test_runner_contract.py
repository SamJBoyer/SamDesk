"""Graph-runner protocol v1 and the node-model contract, headless.

No Redis, no Dear PyGui: builders, parsers, validation, deadlines, cable
kinds, and a small model driven through a fake port. The design record is
``source/contracts/redis/runner.md``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

import pytest
from samdesk_contracts.actions import ActionError, ActionParam, NodeAction, PinSpec
from samdesk_contracts.runner import kinds, protocol as p
from samdesk_contracts.runner.model import (
    ModelContext,
    NodeModel,
    check_model_class,
    method_name,
)

ROOT = Path(__file__).resolve().parent.parent

MEMBER = {
    "member_id": "671df6ca-d46e-43b8-91a4-855e8a125aad",
    "type": "samdesk",
    "nickname": "Pulse",
    "node_name": "Pulse",
    "position": [128.5, -215.5],
    "parameters": {"TIMER_SEC": "1.0", "TIMER_ON": "0"},
    "data": {"width": 240.0, "height": 120.0, "node_name": "Pulse"},
}
CONNECTION = {
    "src": {"member_id": "a", "name": "when", "role": "out"},
    "dst": {"member_id": "b", "name": "when", "role": "in"},
    "kind": "when",
}


def _every_request() -> list[p.Request]:
    g = "ark"
    return [
        p.lifecycle_start(g),
        p.lifecycle_start(g, create=True),
        p.lifecycle_stop(g),
        p.lifecycle_stop(g, forget=True),
        p.lifecycle_reload(g),
        p.backend_ensure(g, "m1", "CursorCloudFactory", {"MAX_DEPTH": "2"}),
        p.backend_release(g, "m1"),
        p.control_stop(g),
        p.control_reload(g),
        p.design_add_member(g, MEMBER),
        p.design_remove_member(g, "m1"),
        p.design_connect(g, CONNECTION),
        p.design_disconnect(g, CONNECTION),
        p.design_set_parameters(g, "m1", {"TIMER_SEC": "2"}),
        p.design_place(g, "m1", (10, 20)),
        p.design_place(g, "m1", (10, 20), size=(240, 120)),
        p.design_rename(g, "m1", "Every 5 min"),
        p.design_save(g),
        p.action_call(g, "m1", "PULSE"),
        p.action_call(g, "m1", "SEND_TICKET", {"ticket_id": "12"}),
    ]


# --- requests ----------------------------------------------------------------


def test_every_op_has_a_builder_and_round_trips() -> None:
    built = _every_request()
    covered = {(r.family, r.op) for r in built}
    declared = {(family, op) for family, ops in p.OPS.items() for op in ops}
    assert covered == declared
    for req in built:
        fields = req.fields()
        assert all(isinstance(v, str) for v in fields.values())
        assert fields["v"] == p.VERSION
        assert p.parse_request(fields, req.family) == req


def test_streams_keep_lifecycle_and_design_apart_from_actions() -> None:
    streams = {r.family: r.stream for r in _every_request()}
    assert streams == {
        "lifecycle": "RUNNER:LIFECYCLE",
        "backend": "RUNNER:BACKEND",
        "control": "RUNNER:CONTROL:ark",
        "design": "RUNNER:DESIGN:ark",
        "action": "RUNNER:ACTION:ark",
    }
    assert len(set(streams.values())) == len(streams)


def test_request_on_the_wrong_stream_is_refused() -> None:
    fields = p.design_save("ark").fields()
    with pytest.raises(p.ProtocolError, match="design request on the action stream"):
        p.parse_request(fields, p.ACTION)


@pytest.mark.parametrize("v", [None, "", "0", "2", "1.0"])
def test_other_versions_are_refused(v: Any) -> None:
    fields = p.design_save("ark").fields()
    if v is None:
        del fields["v"]
    else:
        fields["v"] = v
    with pytest.raises(p.ProtocolError) as err:
        p.parse_request(fields)
    assert err.value.code == p.E_BAD_VERSION


def test_reply_key_and_default_timeouts() -> None:
    req = p.action_call("ark", "m1", "PULSE")
    assert req.reply_key == f"RUNNER:REPLY:{req.id}"
    assert req.timeout_ms == p.DEFAULT_TIMEOUT_MS["action"]
    assert p.action_call("ark", "m1", "PULSE", timeout_ms=500).timeout_ms == 500


@pytest.mark.parametrize("timeout", [0, -1, p.MAX_TIMEOUT_MS + 1])
def test_timeout_out_of_range(timeout: int) -> None:
    with pytest.raises(p.ProtocolError, match="timeout_ms"):
        p.design_save("ark", timeout_ms=timeout)


def test_unknown_op_missing_field_and_extra_kwarg() -> None:
    fields = p.design_save("ark").fields()
    fields["op"] = "teleport"
    with pytest.raises(p.ProtocolError, match="no op 'teleport'"):
        p.parse_request(fields)
    fields = p.design_remove_member("ark", "m1").fields()
    del fields["member_id"]
    with pytest.raises(p.ProtocolError, match="requires member_id"):
        p.parse_request(fields)
    with pytest.raises(p.ProtocolError, match="does not take"):
        p.request(p.DESIGN, "save", "ark", member_id="m1")


def test_extra_fields_are_ignored_by_readers() -> None:
    fields = {**p.design_save("ark").fields(), "later_addition": "x"}
    assert p.parse_request(fields).op == "save"


def test_backend_ensure_names_the_member_for_its_work_channel() -> None:
    req = p.backend_ensure("ark", "m1", "CursorCloudFactory", {"MAX_DEPTH": "2"})
    assert req.body["parameters"] == {"MAX_DEPTH": "2", "MEMBER_ID": "m1"}


@pytest.mark.parametrize("name", ["", " ark", "ark ", "a:b", "a/b", "a\\b", "a\nb", "x" * 129])
def test_bad_graph_names(name: str) -> None:
    with pytest.raises(p.ProtocolError):
        p.design_save(name)


@pytest.mark.parametrize("member_id", ["", "a:b", "a b", "x" * 129])
def test_bad_member_ids(member_id: str) -> None:
    with pytest.raises(p.ProtocolError):
        p.design_remove_member("ark", member_id)


def test_bad_request_id() -> None:
    with pytest.raises(p.ProtocolError, match="request id"):
        p.design_save("ark", request_id="not-hex")


def test_member_record_validation() -> None:
    req = p.design_add_member("ark", MEMBER)
    # The graph-file shape is kept, extra keys included.
    assert req.body["member"]["data"] == MEMBER["data"]
    assert req.body["member"]["nickname"] == "Pulse"
    for broken, match in [
        ({**MEMBER, "node_name": ""}, "node_name"),
        ({**MEMBER, "position": [1]}, "position"),
        ({**MEMBER, "position": [1, float("nan")]}, "not JSON"),
        ({**MEMBER, "parameters": {"A": 1}}, "must be a string"),
        ({**MEMBER, "data": []}, "data"),
        ({k: v for k, v in MEMBER.items() if k != "member_id"}, "member id"),
    ]:
        with pytest.raises(p.ProtocolError, match=match):
            p.design_add_member("ark", broken)


def test_connection_validation_seats_legacy_kinds() -> None:
    legacy = {**CONNECTION, "kind": "wildcard"}
    assert p.design_connect("ark", legacy).body["connection"]["kind"] == "when"
    flipped = {**CONNECTION, "src": CONNECTION["dst"], "dst": CONNECTION["src"]}
    with pytest.raises(p.ProtocolError, match="role"):
        p.design_connect("ark", flipped)
    with pytest.raises(p.ProtocolError, match="unknown cable kind"):
        p.design_connect("ark", {**CONNECTION, "kind": "laser"})


def test_set_parameters_needs_strings_and_at_least_one() -> None:
    with pytest.raises(p.ProtocolError, match="at least one"):
        p.design_set_parameters("ark", "m1", {})
    with pytest.raises(p.ProtocolError, match="must be a string"):
        p.design_set_parameters("ark", "m1", {"TIMER_SEC": 2})


def test_action_args_must_be_json() -> None:
    with pytest.raises(p.ProtocolError, match="not JSON"):
        p.action_call("ark", "m1", "PULSE", {"x": object()})


# --- deadlines ---------------------------------------------------------------


def test_deadline_runs_on_the_redis_clock() -> None:
    entry = "1700000000000-3"
    assert p.entry_ms(entry) == 1_700_000_000_000
    assert not p.is_expired(entry, 5_000, 1_700_000_005_000)
    assert p.is_expired(entry, 5_000, 1_700_000_005_001)
    with pytest.raises(p.ProtocolError):
        p.entry_ms("*")


# --- replies -----------------------------------------------------------------


def test_replies_round_trip() -> None:
    req = p.design_save("ark")
    ok = p.reply_ok(req.id, {"rev": 4})
    assert p.parse_reply(ok.fields()) == ok
    bad = p.reply_error(req.id, p.E_UNKNOWN_MEMBER, "no member m9")
    assert p.parse_reply(bad.fields()) == bad
    assert p.parse_reply(p.reply_ok(req.id).fields()).result is None


def test_reply_rules() -> None:
    rid = p.new_request_id()
    with pytest.raises(p.ProtocolError, match="unknown error code"):
        p.reply_error(rid, "oops", "x")
    fields = p.reply_ok(rid).fields()
    fields["error"] = p.E_FAILED
    with pytest.raises(p.ProtocolError, match="exactly when ok is false"):
        p.parse_reply(fields)
    timeout = p.timeout_reply(rid)
    assert (timeout.ok, timeout.error) == (False, p.E_TIMEOUT)


# --- snapshots, heartbeat, events --------------------------------------------


def _member_snapshot() -> p.MemberSnapshot:
    return p.MemberSnapshot(
        graph="ark",
        member_id="m1",
        node_name="Pulse",
        status=p.MEMBER_OK,
        state={"running": True, "period": 1.0},
        outputs={"signal": 0.25},
        parameters={"TIMER_SEC": "1.0"},
        backends={},
    )


def test_snapshots_and_heartbeat_round_trip() -> None:
    doc = json.loads((ROOT / "graphs" / "ark.json").read_text(encoding="utf-8"))
    graph = p.GraphSnapshot(
        graph="ark", runner_id="r1", status=p.GRAPH_RUNNING, rev=3, document=doc, path="graphs/ark.json"
    )
    assert p.parse_graph_snapshot(graph.fields()) == graph
    member = _member_snapshot()
    assert p.parse_member_snapshot(member.fields()) == member
    hb = p.Heartbeat(graph="ark", runner_id="r1", pid=42, host="h", status=p.GRAPH_RUNNING, beat_at="t")
    assert p.parse_heartbeat(hb.fields()) == hb
    assert p.state_key("ark") == "RUNNER:STATE:ark"
    assert p.member_key("ark", "m1") == "RUNNER:MEMBER:ark:m1"
    assert p.kept_key("ark", "m1") == "RUNNER:KEPT:ark:m1"
    assert p.heartbeat_key("ark") == "RUNNER:HB:ark"


def test_statuses_are_checked() -> None:
    with pytest.raises(p.ProtocolError, match="status"):
        p.Heartbeat(graph="ark", runner_id="r", pid=1, host="h", status="dancing", beat_at="").fields()
    fields = _member_snapshot().fields()
    fields["status"] = "dancing"
    with pytest.raises(p.ProtocolError, match="status"):
        p.parse_member_snapshot(fields)


def test_events_round_trip() -> None:
    member = _member_snapshot()
    cases = [
        (p.status_event("ark", p.GRAPH_RELOADING, "reload asked"), {"status": "reloading", "detail": "reload asked"}),
        (p.design_event("ark", 7), {"rev": 7}),
        (p.member_event(member), {"member": member}),
        (p.when_event("ark", "m1", "when"), {"member_id": "m1", "pin": "when"}),
        (p.error_event("ark", p.E_FAILED, "boom", member_id="m1"), {"member_id": "m1", "code": "failed", "detail": "boom"}),
        (p.error_event("ark", p.E_FAILED, "runner boom"), {"member_id": "", "code": "failed", "detail": "runner boom"}),
    ]
    for fields, body in cases:
        assert all(isinstance(v, str) for v in fields.values())
        event = p.parse_event(fields)
        assert event.graph == "ark"
        assert dict(event.body) == body
    with pytest.raises(p.ProtocolError, match="unknown event type"):
        p.parse_event({"v": "1", "type": "gossip", "graph": "ark"})


def test_state_must_be_json() -> None:
    snap = p.MemberSnapshot(graph="ark", member_id="m1", node_name="X", status=p.MEMBER_OK, state={"s": {1, 2}})
    with pytest.raises(p.ProtocolError, match="not JSON"):
        snap.fields()


# --- cable kinds -------------------------------------------------------------


def test_one_list_of_kinds() -> None:
    from samdesk_ui import cables as ui_cables

    assert ui_cables.PIN_KINDS is kinds.CABLE_KINDS
    assert ui_cables.ADDRESSING_KINDS is kinds.ADDRESSING_KINDS
    assert set(kinds.BUS_CLASS) == set(kinds.CABLE_KINDS)
    assert set(kinds.BUS_CLASS.values()) == set(kinds.BUS_CLASSES)
    assert kinds.ADDRESSING_KINDS == {"work", "why", "work_order", "task"}
    for kind in kinds.CABLE_KINDS:
        assert ui_cables.kinds_compatible({"kind": kind}, {"kind": kind}) == kinds.kinds_compatible(kind, kind)


def test_legacy_kinds_match_graph_load() -> None:
    from samdesk_canvas.board.graph_model import _read_connection

    for old, new in kinds.LEGACY_KINDS.items():
        loaded = _read_connection("t", 0, {**CONNECTION, "kind": old})
        assert loaded["kind"] == new == kinds.canonical_kind(old)


def test_tracked_graphs_have_only_known_kinds() -> None:
    for path in sorted((ROOT / "graphs").rglob("*.json")):
        if any(part.startswith(".") for part in path.relative_to(ROOT).parts):
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        for conn in doc.get("connections", []):
            p.check_connection(conn)  # raises on an unknown kind or a bad end
        for member in doc.get("members", {}).values():
            p.check_member(member)


# --- node model --------------------------------------------------------------


class FakePort:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.inputs: dict[str, Any] = {}

    def write(self, pin: str, value: Any) -> None:
        self.calls.append(("write", pin, value))

    def emit(self, pin: str) -> None:
        self.calls.append(("emit", pin))

    def deliver(self, pin: str, packet: Mapping[str, Any]) -> None:
        self.calls.append(("deliver", pin, dict(packet)))

    def dispatch(self, pin: str, contract: Mapping[str, Any]) -> list[str]:
        self.calls.append(("dispatch", pin, dict(contract)))
        return ["order-1"]

    def read(self, pin: str) -> Any:
        return self.inputs.get(pin)

    def connected(self, pin: str) -> bool:
        return pin in self.inputs

    def changed(self) -> None:
        self.calls.append(("changed",))

    def call_later(self, delay_sec: float, fn):  # noqa: ANN001
        raise NotImplementedError

    def submit(self, fn, on_done=None, on_error=None) -> None:  # noqa: ANN001
        raise NotImplementedError


class Counter(NodeModel):
    """A test model: counts WHEN pulses, outputs the count, can be reset."""

    node_name = "Counter"
    pins = (
        PinSpec("when", "when", "in"),
        PinSpec("signal", "signal", "out"),
        PinSpec("when", "when", "out"),
        PinSpec("task", "task", "out"),
    )
    parameter_names = ("STEP",)
    actions = (
        NodeAction(
            name="RESET",
            fn="counter_app.reset",
            summary="Set the count.",
            params=(ActionParam("to", "int", "new count", required=False),),
        ),
    )
    inputs = (NodeAction(name="nudge", fn="nudge", summary="View input."),)

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self.count = 0

    def state(self) -> dict[str, Any]:
        return {"count": self.count}

    def restore(self, state: Mapping[str, Any]) -> None:
        self.count = int(state.get("count", 0))

    def on_when(self, pin: str) -> None:
        self.count += int(self.parameters()["STEP"] or 1)
        self.emit_value("signal", float(self.count))
        self.emit_when("when")
        self.changed()

    def reset(self, to: int = 0) -> int:
        self.count = to
        self.changed()
        return self.count

    def nudge(self) -> None:
        self.count += 100


def _counter(**parameters: str) -> tuple[Counter, FakePort]:
    port = FakePort()
    return Counter(ModelContext(graph="ark", member_id="m1", port=port, parameters=parameters)), port


def test_model_contract_holds_for_the_test_model() -> None:
    assert check_model_class(Counter) == []


def test_value_is_written_before_the_when_fires() -> None:
    model, port = _counter(STEP="2")
    model.on_when("when")
    assert port.calls == [("write", "signal", 2.0), ("emit", "when"), ("changed",)]


def test_emit_helpers_check_the_declared_pin() -> None:
    model, port = _counter()
    with pytest.raises(ValueError, match="no out pin 'color'"):
        model.emit_value("color", (1, 2, 3))
    with pytest.raises(ValueError, match="is a when pin, not a value pin"):
        model.emit_value("when", 1.0)
    assert model.emit_work("task", {"repo_url": "x"}) == ["order-1"]
    assert port.calls[-1] == ("dispatch", "task", {"repo_url": "x"})


def test_actions_and_inputs_run_on_the_model() -> None:
    model, _ = _counter()
    assert method_name(Counter.actions[0]) == "reset"
    assert model.call("reset", {"to": 5}) == 5  # case ignored
    model.call("nudge")
    assert model.state() == {"count": 105}
    with pytest.raises(ActionError, match="no action"):
        model.call("LAUNCH")
    with pytest.raises(ActionError, match="must be int"):
        model.call("RESET", {"to": "five"})


def test_state_restores_across_instances() -> None:
    model, _ = _counter()
    model.call("RESET", {"to": 9})
    other, _ = _counter()
    other.restore(json.loads(json.dumps(model.state())))
    assert other.state() == {"count": 9}
    other.restore({})  # an older or empty snapshot is not an error
    assert other.state() == {"count": 0}


def test_parameters() -> None:
    model, port = _counter(STEP="1", OTHER="x")
    assert model.parameters() == {"STEP": "1"}  # undeclared names are dropped
    assert model.set_parameters({"STEP": "3"}) == {"STEP": "3"}
    assert model.set_parameters({"STEP": "3"}) == {}
    assert port.calls.count(("changed",)) == 1
    with pytest.raises(ValueError, match="no parameter"):
        model.set_parameters({"NOPE": "1"})


def test_check_model_class_finds_contract_breaks() -> None:
    class Broken(NodeModel):
        node_name = "Broken"
        pins = (PinSpec("task", "task", "in"), PinSpec("work", "work", "in"), PinSpec("x", "laser", "out"))
        backends = ("BrokenBackend",)
        backend_parameter_names = ("GHOST",)
        address_sink = True
        tick_hz = 30.0
        actions = (NodeAction(name="GO", fn="broken_app.go", summary="Go."),)

    problems = "\n".join(check_model_class(Broken))
    for expected in [
        "state() and restore() are required",
        "unknown kind 'laser'",
        "at most one addressing input",
        "address_sink needs exactly one",
        "would both listen",
        "tick_hz",
        "GHOST",
        "no method 'go'",
    ]:
        assert expected in problems
