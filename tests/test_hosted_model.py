"""``samdesk_ui.hosted_model``: the canvas hosts a node's model until the canvas is a viewer.

Headless: a fake ``GraphBus`` stands in for the canvas board, so no Dear
PyGui context is made. These pin the adapter's contract that every migrated
view relies on (``source/contracts/redis/runner.md``, "Hosting a model in the
canvas until the cutover").
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Optional

import pytest

from samdesk_contracts import offload
from samdesk_contracts.actions import ActionError, ActionParam, NodeAction, PinSpec
from samdesk_contracts.runner.model import ModelContext, NodeModel
from samdesk_ui import cables
from samdesk_ui.cables import pin_tag
from preview_binding import HostedModel
from samdesk_ui.hosted_model import ModelView

from pulse_model import PulseModel


class FakeBus:
    """The parts of the canvas ``CableGraph`` a hosted model touches."""

    zoom = 1.0
    clock = 0.0

    def __init__(self) -> None:
        self.values: dict[str, Any] = {}
        self.links: dict[str, str] = {}  # dst pin -> src pin
        self.hooks: dict[str, dict[str, Any]] = {}
        self.pulse_handlers: dict[str, Callable[[], None]] = {}
        self.json_handlers: dict[str, Callable[[Mapping[str, Any]], None]] = {}
        self.emitted: list[str] = []
        self.delivered: list[tuple[str, dict]] = []

    def graph_name(self) -> str:
        return "demo"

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

    def bind_json(self, pin: str, handler: Callable[[Mapping[str, Any]], None]) -> None:
        self.json_handlers[pin] = handler

    def emit(self, pin: str) -> None:
        self.emitted.append(pin)
        self.values[pin] = 1.0
        for dst, src in self.links.items():
            if src == pin and dst in self.pulse_handlers:
                self.pulse_handlers[dst]()

    def deliver(self, pin: str, packet: Mapping[str, Any]) -> None:
        self.delivered.append((pin, dict(packet)))
        for dst, src in self.links.items():
            if src == pin and dst in self.json_handlers:
                self.json_handlers[dst](dict(packet))

    def tick(self, dt: float) -> None:
        for hooks in list(self.hooks.values()):
            hooks["evaluate"](dt)


@pytest.fixture
def bus():
    live = FakeBus()
    cables.bind_graph(live)
    yield live
    cables.bind_graph(None)


class Probe(NodeModel):
    """Every port feature, with a log of what the model saw."""

    node_name = "Probe"
    pins = (
        PinSpec("level", "signal", "in"),
        PinSpec("json", "json", "in"),
        PinSpec("when", "when", "in"),
        PinSpec("out", "repo", "out"),
        PinSpec("when", "when", "out"),
    )
    inputs = (
        NodeAction(
            name="set",
            fn="probe.set",
            summary="set a value",
            params=(ActionParam("text", "str", "the value"),),
        ),
        NodeAction(name="boom", fn="probe.boom", summary="raise"),
    )
    tick_hz = 10.0

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self.seen: list[tuple] = []
        self.text = ""
        self.started = 0
        self.stopped = 0
        self.ticks: list[float] = []

    def state(self) -> dict[str, Any]:
        return {"text": self.text}

    def restore(self, state: Mapping[str, Any]) -> None:
        pass

    def start(self) -> None:
        self.started += 1
        self.emit_value("out", "hello")

    def stop(self) -> None:
        self.stopped += 1

    def on_value(self, pin: str, value: Any) -> None:
        self.seen.append(("value", pin, value))

    def on_when(self, pin: str) -> None:
        self.seen.append(("when", pin))
        if pin == "when":
            raise RuntimeError("a hook that raises is reported, not fatal")

    def tick(self, dt: float) -> None:
        self.ticks.append(dt)

    def set(self, text: str) -> str:
        self.text = text
        self.changed()
        self.changed()
        return text

    def boom(self) -> None:
        raise RuntimeError("boom")


def hosted_probe(tag: str = "samdesk::p1") -> tuple[HostedModel, list[dict]]:
    renders: list[dict] = []
    hosted = HostedModel(Probe, tag_prefix=tag, render=renders.append)
    return hosted, renders


def test_attach_registers_binds_inputs_and_starts(bus: FakeBus) -> None:
    hosted, renders = hosted_probe()
    close = hosted.attach()
    model = hosted.model
    assert "samdesk::p1" in bus.hooks
    assert set(bus.pulse_handlers) == {pin_tag("samdesk::p1", "when", "in")}
    assert set(bus.json_handlers) == {pin_tag("samdesk::p1", "json", "in")}
    assert model.started == 1 and model.ctx.member_id == "p1" and model.ctx.graph == "demo"
    assert bus.values[pin_tag("samdesk::p1", "out", "out")] == "hello"
    assert renders == [{"text": ""}]
    close()
    assert model.stopped == 1 and "samdesk::p1" not in bus.hooks
    close()
    assert model.stopped == 1


def test_a_call_renders_once_after_the_outermost_return(bus: FakeBus) -> None:
    hosted, renders = hosted_probe()
    hosted.attach()
    renders.clear()
    assert hosted.call("set", {"text": "a"}) == "a"
    assert renders == [{"text": "a"}]
    with pytest.raises(ActionError, match="must be str"):
        hosted.call("set", {"text": 3})
    with pytest.raises(RuntimeError, match="boom"):
        hosted.call("boom")
    with pytest.raises(ActionError, match="no action"):
        hosted.call("launch")


def test_inputs_arrive_like_on_the_headless_bus(bus: FakeBus) -> None:
    hosted, _ = hosted_probe()
    hosted.attach()
    model = hosted.model
    level = pin_tag("samdesk::p1", "level", "in")
    bus.values["src::signal.out"] = 0.5
    bus.links[level] = "src::signal.out"
    bus.tick(0.016)
    bus.tick(0.016)  # unchanged: no second call
    bus.values["src::signal.out"] = 0.75
    bus.tick(0.016)
    del bus.links[level]
    bus.tick(0.016)
    assert [s for s in model.seen if s[1] == "level"] == [
        ("value", "level", 0.5),
        ("value", "level", 0.75),
        ("value", "level", None),
    ]
    bus.json_handlers[pin_tag("samdesk::p1", "json", "in")]({"event": "e", "delivery": "d", "body": {}})
    assert model.seen[-1] == ("value", "json", {"event": "e", "delivery": "d", "body": {}})
    bus.pulse_handlers[pin_tag("samdesk::p1", "when", "in")]()  # raises inside: reported
    assert model.seen[-1] == ("when", "when")
    assert "a hook that raises" in hosted.error


def test_timers_run_on_the_frame_clock_at_their_own_due_time(bus: FakeBus) -> None:
    hosted = HostedModel(PulseModel, tag_prefix="samdesk::pulse", parameters={"TIMER_ON": "1", "TIMER_SEC": "0.1"})
    hosted.attach()
    out = pin_tag("samdesk::pulse", "when", "out")
    bus.tick(0.05)
    assert bus.emitted == []
    bus.tick(0.06)
    assert bus.emitted == [out]
    bus.tick(0.25)  # one long frame: the re-armed timer fires twice in it
    assert len(bus.emitted) == 3
    assert hosted.state()["pulses"] == 3
    hosted.call("set_timer", {"on": False, "seconds": 0.1})
    bus.tick(1.0)
    assert len(bus.emitted) == 3
    hosted.close()


def test_tick_follows_tick_hz(bus: FakeBus) -> None:
    hosted, _ = hosted_probe()
    hosted.attach()
    for _ in range(12):
        bus.tick(1 / 60)
    assert len(hosted.model.ticks) == 1 and hosted.model.ticks[0] == pytest.approx(0.1, abs=0.02)


def test_value_outputs_are_written_again_each_frame(bus: FakeBus) -> None:
    hosted, _ = hosted_probe()
    hosted.attach()
    out = pin_tag("samdesk::p1", "out", "out")
    bus.values.clear()  # a board reset drops values
    bus.tick(0.016)
    assert bus.values[out] == "hello"


def test_a_view_built_before_the_board_still_answers(bus: FakeBus) -> None:
    """The canvas sets the tag after the view exists; nothing runs until attach."""
    hosted, renders = hosted_probe(tag="primary")
    hosted.tag_prefix = "samdesk::late"
    assert hosted.model.ctx.member_id == "late"
    assert hosted.call("set", {"text": "x"}) == "x"
    assert renders == [{"text": "x"}] and hosted.model.started == 0


def test_worker_callbacks_land_on_the_frame_thread_and_not_after_close(bus: FakeBus) -> None:
    class Worker(Probe):
        node_name = "Worker"

        def start(self) -> None:
            self.ctx.port.submit(lambda: "result", on_done=self.done)

        def done(self, result: str) -> None:
            self.text = result
            self.changed()

    offload.reset()
    renders: list[dict] = []
    hosted = HostedModel(Worker, tag_prefix="samdesk::w", render=renders.append)
    hosted.attach()
    import time

    deadline = time.monotonic() + 5
    while hosted.state()["text"] != "result" and time.monotonic() < deadline:
        offload.drain()
        time.sleep(0.01)
    assert renders[-1] == {"text": "result"}

    other = HostedModel(Worker, tag_prefix="samdesk::w2")
    other.attach()
    other.close()
    time.sleep(0.1)
    offload.drain()
    assert other.state()["text"] == ""
    offload.reset()


class Counter(NodeModel):
    node_name = "Counter"
    pins = (PinSpec("out", "repo", "out"),)
    actions = (NodeAction(name="BUMP", fn="counter.bump", summary="add one"),)

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self.n = 0

    def state(self) -> dict[str, Any]:
        return {"n": self.n}

    def restore(self, state: Mapping[str, Any]) -> None:
        pass

    def bump(self) -> int:
        self.n += 1
        self.changed()
        return self.n


class CounterView(ModelView):
    model_class = Counter

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        super().__init__(parameters)
        self.drawn: list[int] = []
        self.frames = 0
        self.closed = False

    def render(self, state: dict[str, Any]) -> None:
        self.drawn.append(state["n"])

    def frame(self, dt: float) -> None:
        self.frames += 1

    def shutdown(self) -> None:
        self.closed = True
        super().shutdown()


def test_model_view_binds_renders_and_forwards(bus: FakeBus) -> None:
    view = CounterView()
    view._root_tag = "samdesk::c"
    close = view.attach()
    assert view.drawn == [0]
    assert view.request("BUMP") == 1
    assert view.drawn == [0, 1] and view.state() == {"n": 1}
    bus.tick(0.016)
    assert view.frames == 1
    close()
    assert view.closed and view.hosted.closed and "samdesk::c" not in bus.hooks


@pytest.fixture(autouse=True)
def preview_models():
    from preview_binding import bind_preview_models

    with bind_preview_models():
        yield
