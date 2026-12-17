"""Models of the stages and the router (#501): TaskStage, WorkOrderStage, Switch.

Headless: each model runs on a ``samdesk_runtime.ModelHost`` with no Dear
PyGui and no canvas, on the in-memory ``fake_redis`` (WORK hashes, PUBLISH,
pub/sub), as a graph runner hosts it. Task Stage and Switch are
``address_sink`` models: the host subscribes ``WORK:<member_id>`` and calls
``on_address``. A graph runner is the only host of these models; the canvas
views only draw their published state (``test_switch``, ``test_work_order_stage``
and ``test_dispatch_lockin`` keep the view and wiring checks).

The frame-snapshot race fixed in #449 has no counterpart here: the headless bus
reads its cables live, so "connect, then act at once" delivers
(``test_connect_then_act_at_once_*``).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping

import pytest

from fake_redis import FakeServer
from samdesk_contracts.actions import PinSpec
from samdesk_contracts.runner.io_seam import HostIo
from samdesk_contracts.runner.model import ModelContext, NodeModel, check_model_class
from samdesk_contracts.wire import work as work_wire
from samdesk_runtime import ModelHost, Scheduler

from switch_model import SwitchModel
from task_stage_model import ARM_SEC, TaskStageModel
from work_order_stage_model import WorkOrderStageModel

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "source"
REPO = "https://github.com/acme/widgets"

MODELS = {
    "TaskStage": TaskStageModel,
    "WorkOrderStage": WorkOrderStageModel,
    "Switch": SwitchModel,
}


def conn(src: str, src_pin: str, dst: str, dst_pin: str, kind: str) -> dict[str, Any]:
    return {
        "src": {"member_id": src, "name": src_pin, "role": "out"},
        "dst": {"member_id": dst, "name": dst_pin, "role": "in"},
        "kind": kind,
    }


class Factory(NodeModel):
    """A task sink that records each WORK hash it is handed (a factory stand-in)."""

    node_name = "CursorCloudFactory"
    pins = (PinSpec("task", "task", "in"),)
    address_sink = True

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self.orders: list[dict[str, str]] = []

    def state(self) -> dict[str, Any]:
        return {"orders": len(self.orders)}

    def restore(self, state: Mapping[str, Any]) -> None:
        pass

    def on_address(self, pin: str, fields: Mapping[str, str]) -> None:
        self.orders.append(dict(fields))


class OrderSink(Factory):
    """A work-order sink (a Task Stage stand-in) that records each WORK hash."""

    node_name = "OrderSink"
    pins = (PinSpec("work_order", "work_order", "in"),)


class Strings(NodeModel):
    """Writes the string outputs a stage reads: model, repo, target, command; and WHEN."""

    node_name = "Strings"
    pins = (
        PinSpec("model", "model", "out"),
        PinSpec("repo", "repo", "out"),
        PinSpec("target", "target", "out"),
        PinSpec("command", "command", "out"),
        PinSpec("when", "when", "out"),
        PinSpec("work_order", "work_order", "out"),
    )

    def state(self) -> dict[str, Any]:
        return {}

    def restore(self, state: Mapping[str, Any]) -> None:
        pass


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


@pytest.fixture
def host(server: FakeServer):
    scheduler = Scheduler(redis_factory=server.client, name="stages")
    yield ModelHost("stages", scheduler, redis_url="redis://fake")
    scheduler.close()


def _ready(host: ModelHost, *member_ids: str) -> None:
    for member_id in member_ids:
        sub = host.member(member_id).work_subscription
        assert sub is not None and sub.wait_ready(5.0), member_id


def _order(server: FakeServer, member_id: str, **extra: Any) -> str:
    """An order on ``member_id``'s WORK input, as an upstream dispatcher posts it."""
    contract = {"repo_url": REPO, "title": "Fix the lamp", "instructions": "Fix it.", "ref": "dev"}
    contract.update(extra)
    return work_wire.dispatch_work(server.client(), member_id, contract)


def _wait(host: ModelHost, predicate, timeout: float = 5.0) -> None:
    assert host.scheduler.run_until(predicate, timeout=timeout)


def _stage_graph(host: ModelHost, *, when: bool):
    """Strings → stage (model, optional WHEN) → factory."""
    strings = host.add_member("src", "Strings", Strings).model
    stage = host.add_member("stage", "TaskStage", TaskStageModel).model
    factory = host.add_member("fac", "CursorCloudFactory", Factory).model
    host.connect(conn("src", "model", "stage", "model", "model"))
    if when:
        host.connect(conn("src", "when", "stage", "when", "when"))
    host.connect(conn("stage", "task", "fac", "task", "task"))
    host.start()
    strings.emit_value("model", "grok-4.7")
    _ready(host, "stage", "fac")
    return strings, stage, factory


# --- the contract --------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(MODELS))
def test_every_model_fits_the_contract(name: str) -> None:
    cls = MODELS[name]
    assert check_model_class(cls) == []
    assert cls.node_name == name
    assert issubclass(cls, HostIo)


@pytest.mark.parametrize("name", sorted(MODELS))
def test_the_model_declares_the_same_pins_and_actions_as_the_view(name: str) -> None:
    from samdesk_contracts.discovery import node_module

    entry = node_module(name)
    spec = entry.get_model_spec()
    assert spec.name == name and spec.model is MODELS[name]
    actions = __import__(f"{entry.__name__.removesuffix('_node')}_actions")
    assert spec.model.pins == actions.PINS
    assert spec.model.actions == actions.ACTIONS


def test_the_sinks_are_address_sinks_and_the_sender_is_not() -> None:
    assert TaskStageModel.address_sink and SwitchModel.address_sink
    assert not WorkOrderStageModel.address_sink


def test_loading_the_model_specs_imports_no_dear_pygui() -> None:
    """The runner imports each entry module for ``get_model_spec``; the view stays unloaded."""
    names = sorted(MODELS)
    code = (
        "import sys\n"
        "from samdesk_contracts.discovery import load_model_spec\n"
        "from samdesk_contracts.runner.model import check_model_class\n"
        f"for name in {names!r}:\n"
        "    spec = load_model_spec(name)\n"
        "    assert spec is not None and spec.name == name, name\n"
        "    assert check_model_class(spec.model) == [], name\n"
        "leaked = sorted(m for m in sys.modules if m.split('.')[0] in "
        "{'dearpygui', 'samdesk_ui', 'samdesk_canvas', 'samdesk_engine'} or m.endswith('_app'))\n"
        "print(','.join(leaked))\n"
    )
    env = {
        "PYTHONPATH": str(SOURCE / "contracts"),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "SAMDESK_LOGS_ROOT": os.environ.get("SAMDESK_LOGS_ROOT", ""),
    }
    out = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""


def test_the_runner_catalog_finds_the_three_models() -> None:
    from samdesk_runtime.runner.catalog import ModelCatalog

    catalog = ModelCatalog()
    for name, cls in MODELS.items():
        entry = catalog.lookup(name)
        assert entry.model is cls and not entry.failed and entry.problem == "", name


# --- Task Stage -----------------------------------------------------------------


def test_an_uncabled_when_passes_the_order_on_at_once_with_its_order_id(
    host: ModelHost, server: FakeServer
) -> None:
    _strings, stage, factory = _stage_graph(host, when=False)
    order_id = _order(server, "stage")
    _wait(host, lambda: factory.orders)
    (got,) = factory.orders
    assert got["order_id"] == order_id  # the WORK hash keeps its identity
    assert got["input_id"] == "fac"
    assert got["who"] == got["model"] == "grok-4.7"
    assert got["when"] == "now"
    assert got["where"] == got["graphtype"] == "CursorCloudFactory"
    assert got["what"] == got["repo_url"] == REPO
    assert got["why"] == got["instructions"] == "Fix it."
    assert "output_id" not in got  # a forward stamps nothing of its own
    assert stage.held is None and stage.fault == ""
    assert host.snapshot("stage")["state"]["sent"] == 1


def test_a_cabled_when_holds_the_newest_order_until_the_pulse(
    host: ModelHost, server: FakeServer
) -> None:
    strings, stage, factory = _stage_graph(host, when=True)
    _order(server, "stage", title="Alpha")
    _wait(host, lambda: stage.held is not None)
    newest = _order(server, "stage", title="Beta")
    _wait(host, lambda: (stage.held or {}).get("title") == "Beta")
    assert factory.orders == []
    assert host.snapshot("stage")["state"]["waiting"] is True

    strings.emit_value("model", "composer")  # the model is read at release time
    strings.emit_when("when")
    _wait(host, lambda: factory.orders)
    (got,) = factory.orders
    assert got["title"] == "Beta" and got["order_id"] == newest
    assert got["who"] == "composer"
    assert stage.held is None


def _hold_marks(server: FakeServer) -> dict[str, str]:
    return {
        key.removeprefix("WORK:"): fields[work_wire.HELD_BY_FIELD]
        for key, fields in server.hashes.items()
        if key.startswith("WORK:") and work_wire.HELD_BY_FIELD in fields
    }


def test_a_held_order_is_marked_on_its_hash_and_a_replacement_says_so(
    host: ModelHost, server: FakeServer, monkeypatch
) -> None:
    monkeypatch.setattr("task_stage_model.redis_connect", lambda _url=None, **_kw: server.client())
    strings, stage, factory = _stage_graph(host, when=True)
    first = _order(server, "stage", title="Alpha")
    _wait(host, lambda: stage.held is not None)
    assert _hold_marks(server) == {first: "stages:stage"}

    second = _order(server, "stage", title="Beta")
    _wait(host, lambda: (stage.held or {}).get("title") == "Beta")
    # The replaced order is free again, the new one is held, and the stage says so.
    assert _hold_marks(server) == {second: "stages:stage"}
    assert stage.note == f"replaced held order {first}"

    strings.emit_when("when")
    _wait(host, lambda: factory.orders)
    assert _hold_marks(server) == {}
    assert work_wire.HELD_BY_FIELD not in factory.orders[0]


def test_a_deleted_stage_releases_its_hold_and_a_redis_failure_never_loses_the_order(
    host: ModelHost, server: FakeServer, monkeypatch
) -> None:
    monkeypatch.setattr("task_stage_model.redis_connect", lambda _url=None, **_kw: server.client())
    strings, stage, factory = _stage_graph(host, when=True)
    first = _order(server, "stage", title="Alpha")
    _wait(host, lambda: stage.held is not None)
    assert _hold_marks(server) == {first: "stages:stage"}
    stage.forget()  # what the runner calls on remove_member; the unmark is off-loop
    assert stage.held is None
    _wait(host, lambda: _hold_marks(server) == {})

    second = _order(server, "stage", title="Beta")
    _wait(host, lambda: (stage.held or {}).get("title") == "Beta")
    # Redis fails while the order is sent: the unmark is lost, the order is not.
    server.down = True
    stage.stamp()
    server.down = False
    assert stage.held is None
    # The stale mark is left behind; claims ignore it once the holder is gone.
    assert _hold_marks(server) == {second: "stages:stage"}


def test_a_restored_held_order_is_marked_again_on_start(server: FakeServer, monkeypatch) -> None:
    monkeypatch.setattr("task_stage_model.redis_connect", lambda _url=None, **_kw: server.client())

    class Port:
        def connected(self, pin: str) -> bool:
            return pin == "when"

        def read(self, pin: str) -> str:
            return ""

    order_id = "o-held"
    server.client().hset(work_wire.work_key(order_id), mapping={"order_id": order_id, "title": "Alpha"})
    ctx = ModelContext(graph="g", member_id="stage", port=Port(), redis_url="redis://fake")  # type: ignore[arg-type]
    stage = TaskStageModel(ctx)
    stage.restore({"held": {"title": "Alpha", "order_id": order_id}, "stamps": 1})
    assert _hold_marks(server) == {}
    stage.start()
    assert _hold_marks(server) == {order_id: "g:stage"}
    # A restored order whose hash is gone is not resurrected as a hash.
    server.hashes.pop(f"WORK:{order_id}")
    stage.start()
    assert _hold_marks(server) == {}


def test_the_release_window_is_about_two_seconds() -> None:
    assert ARM_SEC == 2.0


def test_a_when_before_the_order_arms_one_release(host: ModelHost, server: FakeServer) -> None:
    _strings, stage, factory = _stage_graph(host, when=True)
    now = [100.0]
    stage._now = lambda: now[0]
    host.call("stage", "STAMP")
    assert stage.note == "nothing held" and stage.arm_open()
    _order(server, "stage", title="Alpha")
    _wait(host, lambda: factory.orders)
    assert [o["title"] for o in factory.orders] == ["Alpha"]
    assert not stage.arm_open() and stage.note == ""

    _order(server, "stage", title="Beta")  # the window is spent: this one waits
    _wait(host, lambda: stage.held is not None)
    assert [o["title"] for o in factory.orders] == ["Alpha"]

    host.call("stage", "STAMP")
    _wait(host, lambda: len(factory.orders) == 2)
    host.call("stage", "STAMP")  # nothing held again: arms
    now[0] += ARM_SEC + 0.1  # ... and the window closes
    _order(server, "stage", title="Late")
    _wait(host, lambda: (stage.held or {}).get("title") == "Late")
    assert len(factory.orders) == 2


def test_cutting_the_when_cable_sends_what_was_held(host: ModelHost, server: FakeServer) -> None:
    _strings, stage, factory = _stage_graph(host, when=True)
    _order(server, "stage", title="Alpha")
    _wait(host, lambda: stage.held is not None)
    host.disconnect(conn("src", "when", "stage", "when", "when"))
    _wait(host, lambda: factory.orders)  # the logic tick notices
    assert factory.orders[0]["title"] == "Alpha" and stage.held is None


def test_no_task_cable_and_a_dead_factory_are_faults(host: ModelHost, server: FakeServer) -> None:
    host.add_member("stage", "TaskStage", TaskStageModel)
    host.start()
    _ready(host, "stage")
    order_id = _order(server, "stage")
    stage = host.member("stage").model
    _wait(host, lambda: stage.fault)
    assert stage.fault == f"no TASK input — order {order_id} not forwarded"
    assert server.client().hgetall(work_wire.work_key(order_id))  # kept for inspection

    host.add_member("fac", "CursorCloudFactory", Factory)  # never started: nobody listens
    host.connect(conn("stage", "task", "fac", "task", "task"))
    order_id = _order(server, "stage")
    _wait(host, lambda: "not listening" in stage.fault)
    assert stage.fault == f"factory not listening — fac missed order {order_id}"


def test_an_order_for_another_input_is_dropped(host: ModelHost, server: FakeServer) -> None:
    _strings, stage, factory = _stage_graph(host, when=False)
    stage.on_address("work_order", {"input_id": "someone-else", "title": "x", "order_id": "o"})
    assert factory.orders == [] and stage.sent == 0


def test_task_stage_state_survives_a_restore() -> None:
    class Port:
        def connected(self, pin: str) -> bool:
            return pin == "when"

    ctx = ModelContext(graph="g", member_id="stage", port=Port())  # type: ignore[arg-type]
    stage = TaskStageModel(ctx)
    stage.held = {"title": "Alpha", "order_id": "o-1"}
    stage.stamps, stage.sent, stage.note = 3, 2, ""
    again = TaskStageModel(ctx)
    again.restore(stage.state())
    assert again.held == {"title": "Alpha", "order_id": "o-1"}
    assert (again.stamps, again.sent) == (3, 2)
    again.restore({})  # an older or empty snapshot
    assert again.held is None and again.sent == 0


def test_work_order_stage_published_survives_a_restore() -> None:
    class Port:
        def connected(self, pin: str) -> bool:
            return False

    ctx = ModelContext(graph="g", member_id="wo", port=Port())  # type: ignore[arg-type]
    stage = WorkOrderStageModel(ctx)
    stage.published = (REPO, "dev", "fix the lamp")
    again = WorkOrderStageModel(ctx)
    again.restore(stage.state())
    assert again.published == (REPO, "dev", "fix the lamp")


# --- Switch ---------------------------------------------------------------------


def _switch_graph(host: ModelHost, route: str = "upper"):
    switch = host.add_member("sw", "Switch", SwitchModel, parameters={"ROUTE": route}).model
    upper = host.add_member("up", "CursorCloudFactory", Factory).model
    lower = host.add_member("low", "CursorCloudFactory", Factory).model
    host.connect(conn("sw", "upper", "up", "task", "task"))
    host.connect(conn("sw", "lower", "low", "task", "task"))
    host.start()
    _ready(host, "sw", "up", "low")
    return switch, upper, lower


def test_switch_routes_to_the_live_output_and_keeps_the_order(
    host: ModelHost, server: FakeServer
) -> None:
    switch, upper, lower = _switch_graph(host)
    first = _order(server, "sw", where="switch")
    _wait(host, lambda: upper.orders)
    assert upper.orders[0]["order_id"] == first
    assert upper.orders[0]["where"] == "CursorCloudFactory"
    assert lower.orders == []

    assert host.call("sw", "TOGGLE") is None
    assert host.snapshot("sw")["parameters"] == {"ROUTE": "lower"}
    second = _order(server, "sw")
    _wait(host, lambda: lower.orders)
    assert lower.orders[0]["order_id"] == second
    assert len(upper.orders) == 1 and switch.fault == ""


def test_switch_route_parameter_is_normalized(host: ModelHost) -> None:
    switch = host.add_member("sw", "Switch", SwitchModel, parameters={"ROUTE": " LOWER "}).model
    assert switch.route == "lower"
    host.set_parameters("sw", {"ROUTE": "sideways"})
    assert switch.route == "upper"


def test_switch_with_no_input_on_its_output_says_so(host: ModelHost, server: FakeServer) -> None:
    switch = host.add_member("sw", "Switch", SwitchModel).model
    host.start()
    _ready(host, "sw")
    order_id = _order(server, "sw")
    _wait(host, lambda: switch.fault)
    assert switch.fault == f"no input on the upper output — order {order_id} not forwarded"


def test_switch_never_forwards_back_to_itself(host: ModelHost, server: FakeServer) -> None:
    switch, upper, _lower = _switch_graph(host)
    host.connect(conn("sw", "upper", "sw", "task", "task"))
    _order(server, "sw")
    _wait(host, lambda: upper.orders)
    host.scheduler.run_for(0.2)
    assert len(upper.orders) == 1 and switch.forwarded == 1


# --- Work Stage -------------------------------------------------------------------


def _work_graph(host: ModelHost, *, when: bool = True):
    strings = host.add_member("src", "Strings", Strings).model
    work = host.add_member("work", "WorkOrderStage", WorkOrderStageModel).model
    stage = host.add_member("stage", "OrderSink", OrderSink).model
    for pin in ("repo", "target", "command"):
        host.connect(conn("src", pin, "work", pin, pin))
    if when:
        host.connect(conn("src", "when", "work", "when", "when"))
    host.connect(conn("work", "work_order", "stage", "work_order", "work_order"))
    host.start()
    _ready(host, "stage")
    return strings, work, stage


def _fill(strings, command: str = "fix the lamp\nkeep the tests") -> None:
    strings.emit_value("repo", "git@github.com:acme/widgets.git")
    strings.emit_value("target", "dev")
    strings.emit_value("command", command)


def test_work_stage_dispatches_only_on_when(host: ModelHost) -> None:
    strings, work, stage = _work_graph(host)
    assert work.note == "empty"  # every pin seated, no value yet
    _fill(strings)
    assert work.note == "ready"
    host.scheduler.run_for(0.5)  # ticks too
    assert stage.orders == [] and work.publishes == 0

    strings.emit_value("command", "a different command")  # a value change is not a trigger
    host.scheduler.run_for(0.3)
    assert stage.orders == []

    strings.emit_when("when")
    _wait(host, lambda: stage.orders)
    (got,) = stage.orders
    assert got["repo_url"] == got["what"] == REPO
    assert got["ref"] == "dev" and got["title"] == "a different command"
    assert got["graphtype"] == "OrderSink" and got["output_id"] == "work"
    assert got["order_id"]
    assert work.note.startswith("sent ")


def test_work_stage_does_not_send_the_same_inputs_twice(host: ModelHost) -> None:
    strings, work, stage = _work_graph(host)
    _fill(strings)
    strings.emit_when("when")
    _wait(host, lambda: stage.orders)
    strings.emit_when("when")  # the same inputs, already delivered
    host.scheduler.run_for(0.3)
    assert len(stage.orders) == 1
    assert work.note == "already sent"
    strings.emit_value("command", "fix the lamp\nkeep the tests")  # the same value again
    host.scheduler.run_for(0.3)
    assert len(stage.orders) == 1 and work.note == "already sent"


def test_work_stage_sends_a_new_order_after_an_input_changes(host: ModelHost) -> None:
    strings, work, stage = _work_graph(host)
    _fill(strings)
    strings.emit_when("when")
    _wait(host, lambda: stage.orders)
    strings.emit_value("target", "#41")
    assert len(stage.orders) == 1  # the change alone sends nothing
    assert work.note == "ready"
    strings.emit_when("when")
    _wait(host, lambda: len(stage.orders) == 2)
    assert stage.orders[1]["issue"] == "41"
    assert stage.orders[1]["instructions"].startswith("Act on #41.")
    assert stage.orders[1]["order_id"] != stage.orders[0]["order_id"]


def test_work_stage_retries_an_undelivered_order_on_when(
    host: ModelHost, server: FakeServer
) -> None:
    strings = host.add_member("src", "Strings", Strings).model
    work = host.add_member("work", "WorkOrderStage", WorkOrderStageModel).model
    for pin in ("repo", "target", "command", "when"):
        host.connect(conn("src", pin, "work", pin, pin))
    host.start()
    host.add_member("sink", "OrderSink", OrderSink)  # cabled, never started: no listener
    host.connect(conn("work", "work_order", "sink", "work_order", "work_order"))
    _fill(strings)
    strings.emit_when("when")
    assert work.note == "not delivered" and "not delivered" in work.fault
    assert work.undelivered is not None
    posted = len(server.published)
    host.scheduler.run_for(0.5)  # a tick does not try again
    assert len(server.published) == posted

    strings.emit_when("when")  # a WHEN does
    assert len(server.published) > posted
    assert work.note == "not delivered"


def test_work_stage_retries_only_the_sinks_that_missed_the_order(host: ModelHost) -> None:
    strings, work, good = _work_graph(host)
    late = host.add_member("late", "OrderSink", OrderSink).model  # cabled, not listening yet
    host.connect(conn("work", "work_order", "late", "work_order", "work_order"))
    _fill(strings)
    strings.emit_when("when")
    _wait(host, lambda: len(good.orders) == 1)
    assert work.note == "not delivered" and work.published is None
    assert work.pending_inputs == {"late"}

    strings.emit_when("when")  # still down: the healthy sink is not sent the order again
    host.scheduler.run_for(0.3)
    assert len(good.orders) == 1 and late.orders == []

    host.start_member("late")
    _ready(host, "late")
    strings.emit_when("when")
    _wait(host, lambda: len(late.orders) == 1)
    assert len(good.orders) == 1  # exactly one WORK for the healthy sink, ever
    assert late.orders[0]["title"] == good.orders[0]["title"]
    assert work.published == work.trio() and work.pending_inputs == set()
    assert work.note.startswith("sent ") and work.fault == ""
    strings.emit_when("when")  # delivered everywhere: nothing more goes out
    host.scheduler.run_for(0.3)
    assert len(good.orders) == 1 and len(late.orders) == 1 and work.note == "already sent"


def test_work_stage_partial_delivery_survives_a_restart(host: ModelHost) -> None:
    strings, work, good = _work_graph(host)
    late = host.add_member("late", "OrderSink", OrderSink).model
    host.connect(conn("work", "work_order", "late", "work_order", "work_order"))
    _fill(strings)
    strings.emit_when("when")
    _wait(host, lambda: len(good.orders) == 1)
    state = work.state()
    assert state["pending_inputs"] == ["late"] and state["undelivered"] is not None

    fresh = WorkOrderStageModel(ModelContext(graph="g", member_id="work", port=work.ctx.port))
    fresh.restore(state)
    assert fresh.pending_inputs == {"late"} and fresh.undelivered == work.undelivered
    host.start_member("late")
    _ready(host, "late")
    fresh.start()
    fresh.on_when("when")
    _wait(host, lambda: len(late.orders) == 1)
    assert len(good.orders) == 1 and fresh.published == fresh.trio()


def test_work_stage_retries_a_refused_order_on_when() -> None:
    class Port:
        def __init__(self) -> None:
            self.refuse = True
            self.sent: list[dict[str, Any]] = []

        def connected(self, pin: str) -> bool:
            return True

        def read(self, pin: str) -> Any:
            return {"repo": REPO, "target": "dev", "command": "fix it"}.get(pin)

        def dispatch(self, pin: str, contract: Mapping[str, Any]) -> list[str]:
            if self.refuse:
                raise ConnectionError("down")
            self.sent.append(dict(contract))
            return ["o1"]

        def changed(self) -> None:
            pass

    port = Port()
    model = WorkOrderStageModel(ModelContext(graph="g", member_id="work", port=port))  # type: ignore[arg-type]
    model.start()
    assert model.note == "ready"
    model.on_when("when")
    assert model.note == "redis down" and "redis down" in model.fault and port.sent == []
    model.tick(0.2)
    assert port.sent == []  # a tick never dials
    port.refuse = False
    model.on_when("when")
    assert len(port.sent) == 1 and model.note.startswith("sent ")
    assert model.redis_gave_up is None


def test_work_stage_face_says_unplugged_or_empty_never_missing(host: ModelHost) -> None:
    strings = host.add_member("src", "Strings", Strings).model
    work = host.add_member("work", "WorkOrderStage", WorkOrderStageModel).model
    host.connect(conn("src", "repo", "work", "repo", "repo"))
    host.start()
    # TARGET and COMMAND have no cable: unplugged. REPO is seated with no value yet.
    assert work.note == "unplugged"
    assert work.state()["plugged"] == {"repo": True, "target": False, "command": False}
    strings.emit_value("repo", REPO)
    host.connect(conn("src", "target", "work", "target", "target"))
    work.refresh()
    assert work.note == "unplugged: command"
    host.connect(conn("src", "command", "work", "command", "command"))
    work.refresh()
    assert work.note == "empty"  # seated, nothing on the cables yet
    strings.emit_value("target", "dev")
    assert work.note == "empty: command"
    strings.emit_value("command", "fix it")
    assert work.note == "unplugged: when"  # every input is there; nothing can send
    host.connect(conn("src", "when", "work", "when", "when"))
    work.refresh()
    assert work.note == "no input"  # ready, but no task stage is cabled
    assert "missing" not in work.note


def test_work_stage_does_not_send_when_a_cable_is_seated(
    host: ModelHost, server: FakeServer
) -> None:
    strings, work, _stage = _work_graph(host)
    host.add_member("sink2", "OrderSink", OrderSink)
    _fill(strings)
    strings.emit_when("when")
    _wait(host, lambda: work.published is not None)
    count = len(server.published)
    host.connect(conn("work", "work_order", "sink2", "work_order", "work_order"))
    host.scheduler.run_for(0.5)
    assert len(server.published) == count  # a new cable is not a trigger


def test_work_stage_does_not_repost_after_a_restart() -> None:
    class Port:
        def connected(self, pin: str) -> bool:
            return True

        def read(self, pin: str) -> Any:
            return {"repo": REPO, "target": "dev", "command": "fix it"}[pin]

        def dispatch(self, pin: str, contract: Mapping[str, Any]) -> list[str]:
            raise AssertionError("posted again")

        def changed(self) -> None:
            pass

    ctx = ModelContext(graph="g", member_id="work", port=Port())  # type: ignore[arg-type]
    model = WorkOrderStageModel(ctx)
    model.restore({"published": [REPO, "dev", "fix it"], "sent_line": "sent 12:00"})
    model.start()
    assert model.note == "sent 12:00"
    model.on_when("when")  # a WHEN over the same inputs after a restart sends nothing
    assert model.note == "already sent"


# --- connect, then act at once (#449 on the headless bus) -------------------------------


def test_connect_then_act_at_once_on_the_headless_bus(host: ModelHost, server: FakeServer) -> None:
    """Every cable is seated in the same loop turn as the order that needs it."""
    strings = host.add_member("src", "Strings", Strings).model
    host.add_member("work", "WorkOrderStage", WorkOrderStageModel)
    stage = host.add_member("stage", "TaskStage", TaskStageModel).model
    factory = host.add_member("fac", "CursorCloudFactory", Factory).model
    host.start()
    _ready(host, "stage", "fac")

    # TASK seated, then an order on the stage at once: no frame in between.
    host.connect(conn("stage", "task", "fac", "task", "task"))
    first = _order(server, "stage", title="first")
    _wait(host, lambda: factory.orders)
    assert factory.orders[0]["order_id"] == first and stage.fault == ""

    # The whole chain cabled and fed in one go.
    for pin in ("repo", "target", "command", "when"):
        host.connect(conn("src", pin, "work", pin, pin))
    host.connect(conn("work", "work_order", "stage", "work_order", "work_order"))
    host.connect(conn("src", "model", "stage", "model", "model"))
    strings.emit_value("model", "grok-4.7")
    strings.emit_value("repo", REPO)
    strings.emit_value("target", "dev")
    strings.emit_value("command", "second")
    strings.emit_when("when")
    _wait(host, lambda: len(factory.orders) == 2)
    assert factory.orders[1]["title"] == "second" and factory.orders[1]["who"] == "grok-4.7"
    assert stage.fault == ""


def test_connect_then_act_at_once_through_the_switch(host: ModelHost, server: FakeServer) -> None:
    switch = host.add_member("sw", "Switch", SwitchModel).model
    upper = host.add_member("up", "CursorCloudFactory", Factory).model
    host.start()
    _ready(host, "sw", "up")
    host.connect(conn("sw", "upper", "up", "task", "task"))
    order_id = _order(server, "sw")
    _wait(host, lambda: upper.orders)
    assert upper.orders[0]["order_id"] == order_id and switch.fault == ""
