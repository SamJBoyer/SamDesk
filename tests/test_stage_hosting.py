"""The canvas hosts the stage models until the cutover (#501).

``samdesk_ui.hosted_model.HostedModel`` serves ``address_sink`` models with a
``samdesk_ui.work_listener.WorkListener``: today's canvas WORK subscription,
which hands each order to ``on_address`` at once on its own thread. Headless:
a fake ``GraphBus`` stands in for the canvas board and ``fake_redis`` for
Redis, so no Dear PyGui context and no server are needed.

Pinned here:

- "connect, then act at once" delivers through ``HostedModel`` (the #449 race:
  a cable seated and an order sent before the next frame);
- ``render`` runs only on the frame thread, ``observe`` on whichever thread
  changed the model;
- the passive-copy rule for sinks: while the graph is in ``RUNNER:GRAPHS`` the
  canvas copy is not subscribed to ``WORK:<member_id>`` (so ``PUBLISH`` does not
  count it, and it cannot handle an order the runner serves), and it neither
  forwards nor publishes.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Mapping

import pytest

from fake_redis import FakeRedis, FakeServer
from samdesk_contracts import offload
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.signal import FieldInbox
from samdesk_ui import cables
from samdesk_ui.hosted_model import HostedModel

from switch_model import SwitchModel
from task_stage_model import TaskStageModel
from work_order_stage_model import WorkOrderStageModel

GRAPH = "demo"
STAGE = "samdesk::stage"
SWITCH = "samdesk::sw"
WORK = "samdesk::work"
REPO = "https://github.com/acme/widgets"


class FakeBus:
    """The parts of the canvas ``CableGraph`` the stage models touch."""

    zoom = 1.0

    def __init__(self) -> None:
        self.values: dict[str, Any] = {}
        self.links: dict[str, str] = {}  # dst pin -> src pin
        self.addressed: dict[str, list[dict[str, str]]] = {}  # src pin -> sinks
        self.hooks: dict[str, dict[str, Any]] = {}
        self.pulse_handlers: dict[str, Callable[[], None]] = {}

    def graph_name(self) -> str:
        return GRAPH

    @property
    def outgoing(self) -> dict[str, list[str]]:
        return {pin: [s["input_id"] for s in sinks] for pin, sinks in self.addressed.items() if sinks}

    def addressed_inputs(self, pin: str) -> list[dict[str, str]]:
        return [dict(sink) for sink in self.addressed.get(pin, ())]

    def write(self, pin: str, value: Any) -> None:
        self.values[pin] = value

    def read(self, dst: str, default: Any) -> Any:
        src = self.links.get(dst)
        return default if src is None else self.values.get(src, default)

    def connected(self, dst: str) -> bool:
        return dst in self.links

    def attach(self, key: str, **hooks: Any) -> None:
        self.hooks[key] = hooks

    def detach(self, key: str) -> None:
        self.hooks.pop(key, None)

    def bind_when(self, pin: str, handler: Callable[[], None]) -> None:
        self.pulse_handlers[pin] = handler

    def bind_json(self, pin: str, handler: Any) -> None:
        pass

    def emit(self, pin: str) -> None:
        for dst, src in self.links.items():
            if src == pin and dst in self.pulse_handlers:
                self.pulse_handlers[dst]()

    def tick(self, dt: float = 0.016) -> None:
        offload.drain()
        for hooks in list(self.hooks.values()):
            hooks["evaluate"](dt)


class Redis(FakeRedis):
    """``fake_redis`` plus the two calls the canvas copy makes: ``ping`` and ``SISMEMBER``."""

    def __init__(self, server: FakeServer, graphs: set[str]) -> None:
        super().__init__(server)
        self.graphs = graphs

    def ping(self) -> bool:
        self._check()
        return True

    def sismember(self, key: str, member: str) -> bool:
        self._check()
        return key == "RUNNER:GRAPHS" and member in self.graphs


@pytest.fixture
def bus():
    live = FakeBus()
    cables.bind_graph(live)
    yield live
    cables.bind_graph(None)


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


@pytest.fixture
def graphs() -> set[str]:
    """``RUNNER:GRAPHS``: the graphs a runner hosts."""
    return set()


@pytest.fixture
def hosted(bus, server, graphs):
    made: list[HostedModel] = []

    def make(model_cls, tag_prefix: str, **options: Any) -> HostedModel:
        model = HostedModel(
            model_cls,
            tag_prefix=tag_prefix,
            redis_factory=lambda: Redis(server, graphs),
            **options,
        )
        if model.listener is not None:
            model.listener.passive_check_sec = 0.05
        made.append(model)
        return model

    yield make
    for model in made:
        model.close()


def _wait(predicate, timeout: float = 5.0, message: str = "the condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {message}")


@pytest.fixture
def factory(server):
    """A listening factory on ``WORK:fac``."""
    inbox = FieldInbox(server.client(), work_wire.work_channel("fac"))
    inbox.listen()
    got: list[dict[str, str]] = []

    def received(count: int) -> list[dict[str, str]]:
        def ready() -> bool:
            for ref in inbox.drain(timeout=0.02):
                got.append(server.client().hgetall(ref["key"]))
            return len(got) >= count

        _wait(ready, message=f"{count} order(s) at the factory")
        return got

    yield received
    inbox.close()


def _order(server: FakeServer, member_id: str, **extra: Any) -> str:
    contract = {"repo_url": REPO, "title": "Fix the lamp", "instructions": "Fix it."}
    contract.update(extra)
    return work_wire.dispatch_work(server.client(), member_id, contract)


def _cable_task(bus: FakeBus, tag_prefix: str, pin: str = "task") -> None:
    bus.addressed[f"{tag_prefix}::{pin}.out"] = [{"input_id": "fac", "graphtype": "CursorCloudFactory"}]


# --- connect, then act at once -----------------------------------------------------


def test_a_task_cable_seated_then_an_order_at_once_is_forwarded(
    bus, server, hosted, factory
) -> None:
    stage = hosted(TaskStageModel, STAGE)
    stage.attach()
    assert stage.listener is not None and stage.listener.wait_ready(5.0)
    # No frame between the cable and the order.
    _cable_task(bus, STAGE)
    order_id = _order(server, "stage")
    (got,) = factory(1)
    assert got["order_id"] == order_id and got["when"] == "now"
    assert got["where"] == got["graphtype"] == "CursorCloudFactory"
    assert stage.model.fault == ""


def test_a_switch_cable_seated_then_an_order_at_once_is_forwarded(
    bus, server, hosted, factory
) -> None:
    switch = hosted(SwitchModel, SWITCH)
    switch.attach()
    assert switch.listener.wait_ready(5.0)
    _cable_task(bus, SWITCH, "upper")
    order_id = _order(server, "sw")
    (got,) = factory(1)
    assert got["order_id"] == order_id


def test_the_whole_chain_cabled_and_fed_in_one_frame(bus, server, hosted, factory) -> None:
    work = hosted(WorkOrderStageModel, WORK)
    stage = hosted(TaskStageModel, STAGE)
    work.attach()
    stage.attach()
    assert stage.listener.wait_ready(5.0)
    for pin, value in (("repo", REPO), ("target", "dev"), ("command", "fix the lamp")):
        bus.values[f"src::{pin}.out"] = value
        bus.links[f"{WORK}::{pin}.in"] = f"src::{pin}.out"
    bus.addressed[f"{WORK}::work_order.out"] = [{"input_id": "stage", "graphtype": "TaskStage"}]
    _cable_task(bus, STAGE)
    bus.tick()  # one frame: the values reach the model, which publishes
    (got,) = factory(1)
    assert got["title"] == "fix the lamp" and got["ref"] == "dev"
    assert work.model.note.startswith("sent ")


# --- threads ---------------------------------------------------------------------------


def test_render_waits_for_the_frame_thread_and_observe_does_not(
    bus, server, hosted, factory
) -> None:
    rendered: list[int] = []
    observed: list[tuple[int, str]] = []
    stage = hosted(
        TaskStageModel,
        STAGE,
        render=lambda state: rendered.append(threading.get_ident()),
        observe=lambda state: observed.append((threading.get_ident(), state["fault"])),
    )
    stage.attach()
    assert stage.listener.wait_ready(5.0)
    rendered.clear()
    order_id = _order(server, "stage")  # no TASK cable: a fault, made on the listener thread
    _wait(lambda: stage.model.fault, message="the fault")
    me = threading.get_ident()
    assert rendered == []  # not drawn off the frame thread
    assert any(thread != me and order_id in fault for thread, fault in observed)
    bus.tick()
    assert rendered == [me]


def test_a_stamp_and_an_order_from_two_threads_send_one_task(
    bus, server, hosted, factory
) -> None:
    stage = hosted(TaskStageModel, STAGE)
    stage.model.when_cabled = True
    stage.attach()
    assert stage.listener.wait_ready(5.0)
    _cable_task(bus, STAGE)
    worker = threading.Thread(target=lambda: stage.call("STAMP"))
    worker.start()
    worker.join(5)
    _order(server, "stage", title="armed")
    assert [o["title"] for o in factory(1)] == ["armed"]


# --- the passive-copy rule for sinks ------------------------------------------------------


def test_a_passive_sink_is_not_subscribed_so_publish_counts_nobody(
    bus, server, hosted, graphs
) -> None:
    graphs.add(GRAPH)
    stage = hosted(TaskStageModel, STAGE)
    stage.attach()
    assert not stage.listener.wait_ready(0.5)
    _wait(lambda: stage.model.passive, message="the passive answer")
    assert stage.model.passive == "view only · runner demo runs this stage"
    # The sender hears that nobody (no runner, no canvas) took the order.
    with pytest.raises(work_wire.WorkUndelivered):
        _order(server, "stage")

    graphs.clear()  # the graph left the running set: the copy subscribes again
    _wait(lambda: stage.listener.wait_ready(0), message="the resubscribe")
    _wait(lambda: not stage.model.passive, message="the active answer")


def test_a_subscribed_sink_unsubscribes_when_a_runner_takes_over(
    bus, server, hosted, graphs
) -> None:
    switch = hosted(SwitchModel, SWITCH)
    switch.attach()
    assert switch.listener.wait_ready(5.0)
    graphs.add(GRAPH)

    def subscribed() -> bool:
        with server.lock:
            return any("WORK:sw" in ps.channels for ps in server.pubsubs)

    _wait(lambda: not subscribed(), message="the unsubscribe")
    assert switch.model.passive


def test_an_order_read_while_owned_is_left_to_the_runner(bus, server, hosted, graphs) -> None:
    stage = hosted(TaskStageModel, STAGE)
    seen: list[dict] = []
    stage.model.on_address = lambda pin, fields: seen.append(dict(fields))  # type: ignore[method-assign]
    listener = stage.listener
    listener._redis = Redis(server, graphs)
    server.client().hset("WORK:o-1", mapping={"order_id": "o-1", "input_id": "stage"})
    graphs.add(GRAPH)
    listener._forward("WORK:o-1")
    assert seen == []
    graphs.clear()
    stage.remember_owned(False)
    listener._forward("WORK:o-1")
    assert [row["order_id"] for row in seen] == ["o-1"]


def test_a_passive_stage_does_not_release_what_it_held(bus, server, hosted, graphs, factory) -> None:
    stage = hosted(TaskStageModel, STAGE)
    stage.model.when_cabled = True
    stage.attach()
    assert stage.listener.wait_ready(5.0)
    _cable_task(bus, STAGE)
    _order(server, "stage", title="Alpha")
    _wait(lambda: stage.model.held is not None, message="the held order")
    graphs.add(GRAPH)
    stage.remember_owned(True)
    stage.call("STAMP")
    assert stage.model.held is not None and stage.model.passive
    assert stage.model.sent == 0


def test_a_passive_work_stage_publishes_nothing(bus, server, hosted, graphs) -> None:
    graphs.add(GRAPH)
    work = hosted(WorkOrderStageModel, WORK)
    work.attach()
    for pin, value in (("repo", REPO), ("target", "dev"), ("command", "fix the lamp")):
        bus.values[f"src::{pin}.out"] = value
        bus.links[f"{WORK}::{pin}.in"] = f"src::{pin}.out"
    bus.addressed[f"{WORK}::work_order.out"] = [{"input_id": "stage", "graphtype": "TaskStage"}]
    bus.tick()
    assert server.published == []
    assert work.model.note == "view only · runner demo runs this stage"
    assert work.model.published is None


def test_a_runner_never_sets_the_probe() -> None:
    """Headless, the model has no probe and acts (``ModelHost`` never hosts a CanvasCopy hook)."""
    assert TaskStageModel.passive_probe is None and TaskStageModel.io is None
