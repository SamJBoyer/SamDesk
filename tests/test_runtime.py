"""samdesk_runtime: scheduler, headless cable bus, and model host (graph runners, wave 1).

Headless: no Dear PyGui, no Xvfb. Addressing and pub/sub use the in-memory
``fake_redis``; one test repeats the WORK round trip on a real Redis
(``redis`` mark, skipped without one).
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Mapping

import pytest

from fake_redis import FakeRedis, FakeServer
from samdesk_contracts.actions import ActionParam, NodeAction, PinSpec
from samdesk_contracts.runner import kinds
from samdesk_contracts.runner.model import ModelContext, NodeModel
from samdesk_contracts.runner.protocol import (
    E_BAD_REQUEST,
    E_CONFLICT,
    E_FAILED,
    E_NOT_RUNNING,
    E_UNKNOWN_ACTION,
    E_UNKNOWN_MEMBER,
    MEMBER_ERROR,
    MEMBER_NO_MODEL,
    MEMBER_OK,
)
from samdesk_contracts.wire.work import WorkUndelivered, WorkUnrouted, load_work
from samdesk_runtime import Cable, HeadlessBus, ModelHost, RunnerError, Scheduler
from samdesk_runtime.subscriptions import wait_until

GRAPH = "ark"


def conn(src: str, src_pin: str, dst: str, dst_pin: str, kind: str) -> dict[str, Any]:
    return {
        "src": {"member_id": src, "name": src_pin, "role": "out"},
        "dst": {"member_id": dst, "name": dst_pin, "role": "in"},
        "kind": kind,
    }


# --- test models -------------------------------------------------------------


class Recorder(NodeModel):
    """Records every input it sees, in order, with the thread it ran on."""

    node_name = "Recorder"
    pins = (
        PinSpec("signal", "signal", "in"),
        PinSpec("repo", "repo", "in"),
        PinSpec("when", "when", "in"),
        PinSpec("json", "json", "in"),
        PinSpec("task", "task", "in"),
    )
    address_sink = True

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self.seen: list[tuple] = []
        self.threads: set[int] = set()

    def state(self) -> dict[str, Any]:
        return {"seen": len(self.seen)}

    def restore(self, state: Mapping[str, Any]) -> None:
        pass

    def on_value(self, pin: str, value: Any) -> None:
        self.threads.add(threading.get_ident())
        self.seen.append(("value", pin, value))

    def on_when(self, pin: str) -> None:
        self.threads.add(threading.get_ident())
        # What a sink reads when WHEN fires: values must already be there.
        self.seen.append(("when", pin, self.read("signal")))

    def on_address(self, pin: str, fields: Mapping[str, str]) -> None:
        self.threads.add(threading.get_ident())
        self.seen.append(("address", pin, dict(fields)))


class Source(NodeModel):
    """Writes and emits on command."""

    node_name = "Source"
    pins = (
        PinSpec("signal", "signal", "out"),
        PinSpec("color", "color", "out"),
        PinSpec("repo", "repo", "out"),
        PinSpec("when", "when", "out"),
        PinSpec("json", "json", "out"),
        PinSpec("task", "task", "out"),
        PinSpec("when", "when", "in"),
    )

    def state(self) -> dict[str, Any]:
        return {}

    def restore(self, state: Mapping[str, Any]) -> None:
        pass

    def on_when(self, pin: str) -> None:
        # Patched back to itself, this would recurse without the re-entry guard.
        self.emit_when("when")


class Counter(NodeModel):
    """Counts WHEN pulses; RESET action; STEP parameter; a view input."""

    node_name = "Counter"
    pins = (
        PinSpec("when", "when", "in"),
        PinSpec("signal", "signal", "out"),
        PinSpec("when", "when", "out"),
    )
    parameter_names = ("STEP",)
    actions = (
        NodeAction(
            name="RESET",
            fn="counter_app.reset",
            summary="Set the count.",
            params=(ActionParam("to", "int", "new count", required=False),),
        ),
        NodeAction(name="EXPLODE", fn="explode", summary="Raises."),
    )
    inputs = (NodeAction(name="nudge", fn="nudge", summary="View input."),)

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self.count = 0
        self.started = 0
        self.stopped = 0
        self.changed_params: list[dict[str, str]] = []

    def state(self) -> dict[str, Any]:
        return {"count": self.count}

    def restore(self, state: Mapping[str, Any]) -> None:
        self.count = int(state.get("count", 0))

    def start(self) -> None:
        self.started += 1
        self.emit_value("signal", float(self.count))

    def stop(self) -> None:
        self.stopped += 1

    def on_when(self, pin: str) -> None:
        self.count += int(self.parameters().get("STEP") or 1)
        self.emit_value("signal", float(self.count))
        self.emit_when("when")
        self.changed()

    def on_parameters(self, changed: Mapping[str, str]) -> None:
        self.changed_params.append(dict(changed))

    def reset(self, to: int = 0) -> int:
        self.count = to
        self.changed()
        return self.count

    def nudge(self) -> None:
        self.count += 100

    def explode(self) -> None:
        raise RuntimeError("boom")


class Ticker(NodeModel):
    node_name = "Ticker"
    tick_hz = 10.0

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self.dts: list[float] = []

    def state(self) -> dict[str, Any]:
        return {"ticks": len(self.dts)}

    def restore(self, state: Mapping[str, Any]) -> None:
        pass

    def tick(self, dt: float) -> None:
        self.dts.append(dt)


class Still(Ticker):
    node_name = "Still"
    tick_hz = 0.0


# --- fixtures ----------------------------------------------------------------


@pytest.fixture
def server() -> FakeServer:
    return FakeServer()


@pytest.fixture
def sched(server: FakeServer):
    scheduler = Scheduler(redis_factory=server.client, name="test")
    yield scheduler
    scheduler.close()


@pytest.fixture
def host(sched: Scheduler) -> ModelHost:
    return ModelHost(GRAPH, sched, redis_url="redis://fake")


# --- scheduler ---------------------------------------------------------------


def test_call_soon_runs_in_order_on_the_loop() -> None:
    with Scheduler() as sched:
        out: list[int] = []
        for i in range(5):
            sched.call_soon(out.append, i)
        assert out == []
        assert sched.run_once() == 5
        assert out == [0, 1, 2, 3, 4]


def test_timers_fire_in_order_never_early_and_on_time() -> None:
    with Scheduler() as sched:
        fired: dict[float, float] = {}
        start = sched.time()
        delays = [0.15, 0.05, 0.10, 0.20]
        for d in delays:
            sched.call_later(d, lambda d=d: fired.__setitem__(d, sched.time() - start))
        assert sched.run_until(lambda: len(fired) == len(delays), timeout=2.0)
        assert list(fired) == sorted(delays)
        for d, at in fired.items():
            assert at >= d, f"{d}s timer fired early at {at:.4f}s"
            # Windows timer granularity is about 16 ms; allow a few ticks of slack.
            assert at - d < 0.08, f"{d}s timer fired {at - d:.4f}s late"


def test_cancelled_timer_does_not_fire() -> None:
    with Scheduler() as sched:
        hits: list[str] = []
        h = sched.call_later(0.02, hits.append, "a")
        sched.call_later(0.04, hits.append, "b")
        h.cancel()
        h.cancel()  # idempotent
        sched.run_for(0.1)
        assert hits == ["b"]


def test_cross_thread_calls_run_on_the_loop_thread_and_stop_works() -> None:
    sched = Scheduler()
    seen: list[int] = []
    loop_ident: list[int] = []

    def driver() -> None:
        time.sleep(0.05)
        sched.call_soon(lambda: seen.append(threading.get_ident()))
        sched.call_later(0.02, sched.stop)

    def run() -> None:
        loop_ident.append(threading.get_ident())
        sched.run()

    t = threading.Thread(target=run)
    t.start()
    threading.Thread(target=driver).start()
    t.join(3.0)
    sched.close()
    assert not t.is_alive()
    assert seen == loop_ident


def test_submit_runs_on_a_worker_and_calls_back_on_the_loop() -> None:
    with Scheduler() as sched:
        main = threading.get_ident()
        out: dict[str, Any] = {}

        def work() -> int:
            out["worker"] = threading.get_ident()
            return 42

        def boom() -> None:
            raise ValueError("nope")

        sched.submit(work, on_done=lambda r: out.update(done=(r, threading.get_ident())))
        sched.submit(boom, on_error=lambda e: out.update(err=(str(e), threading.get_ident())))
        assert sched.run_until(lambda: "done" in out and "err" in out, timeout=2.0)
        assert out["worker"] != main
        assert out["done"] == (42, main)
        assert out["err"] == ("nope", main)


def test_errors_go_to_the_handler_and_the_loop_keeps_running() -> None:
    with Scheduler() as sched:
        caught: list[str] = []
        sched.exception_handler = lambda exc, where: caught.append(str(exc))
        after: list[int] = []

        def bad() -> None:
            raise RuntimeError("callback")

        def worker_bad() -> None:
            raise RuntimeError("worker")

        sched.call_soon(bad)
        sched.call_soon(after.append, 1)
        sched.submit(worker_bad)  # no on_error: the handler gets it
        assert sched.run_until(lambda: len(caught) == 2, timeout=2.0)
        assert after == [1]
        assert sorted(caught) == ["callback", "worker"]


def test_call_every_passes_real_dt_and_skips_rather_than_bursts() -> None:
    with Scheduler() as sched:
        dts: list[float] = []
        rep = sched.call_every(0.05, dts.append)
        sched.run_for(0.32)
        assert 4 <= len(dts) <= 7, dts
        assert all(0.04 < dt < 0.13 for dt in dts), dts
        # Stall the loop for four intervals: one late call with the whole gap, no burst.
        time.sleep(0.2)
        before = len(dts)
        sched.run_once()
        assert len(dts) == before + 1
        assert dts[-1] >= 0.2
        sched.run_once()
        assert len(dts) == before + 1
        rep.cancel()
        sched.run_for(0.12)
        assert len(dts) == before + 1


def test_run_once_does_not_run_callbacks_queued_during_the_batch() -> None:
    with Scheduler() as sched:
        n: list[int] = []

        def again() -> None:
            n.append(1)
            sched.call_soon(again)

        sched.call_soon(again)
        assert sched.run_once() == 1
        assert sched.run_once() == 1
        assert len(n) == 2


def test_subscribe_hands_messages_to_the_loop_with_a_transform(sched: Scheduler, server: FakeServer) -> None:
    client = server.client()
    got: list[tuple[Any, int]] = []
    transformed_on: list[int] = []

    def transform(redis: Any, data: Any) -> str:
        transformed_on.append(threading.get_ident())
        return data.upper()

    sub = sched.subscribe("CHAN", lambda v: got.append((v, threading.get_ident())), transform=transform)
    assert sub.wait_ready(2.0)
    assert client.publish("CHAN", "hi") == 1
    assert sched.run_until(lambda: got, timeout=2.0)
    assert got == [("HI", threading.get_ident())]
    assert transformed_on and transformed_on[0] != threading.get_ident()
    sub.cancel()
    assert wait_until(lambda: client.publish("CHAN", "x") == 0, 2.0)


def test_subscriber_reconnects_after_redis_goes_down(sched: Scheduler, server: FakeServer) -> None:
    faults: list[str] = []
    sched.subscriber.on_fault = faults.append
    got: list[str] = []
    sub = sched.subscribe("CHAN", got.append)
    assert sub.wait_ready(2.0)
    server.down = True
    assert wait_until(lambda: not sub.ready, 2.0)
    server.down = False
    assert sub.wait_ready(3.0)
    server.client().publish("CHAN", "back")
    assert sched.run_until(lambda: got == ["back"] and faults, timeout=2.0)
    assert "down" in faults[0]


# --- bus: values, WHEN, packets ------------------------------------------------


def _pair(host: ModelHost) -> tuple[Source, Recorder]:
    src = host.add_member("src", "Source", Source).model
    dst = host.add_member("dst", "Recorder", Recorder).model
    assert isinstance(src, Source) and isinstance(dst, Recorder)
    return src, dst


def test_value_propagates_to_every_sink_only_when_it_changes(host: ModelHost) -> None:
    src, a = _pair(host)
    b = host.add_member("dst2", "Recorder", Recorder).model
    host.connect(conn("src", "signal", "dst", "signal", "signal"))
    host.connect(conn("src", "signal", "dst2", "signal", "signal"))
    src.emit_value("signal", 0.5)
    src.emit_value("signal", 0.5)  # unchanged: no call
    src.emit_value("signal", 0.75)
    assert a.seen == [("value", "signal", 0.5), ("value", "signal", 0.75)]
    assert b.seen == a.seen
    assert a.read("signal") == 0.75 and a.connected("signal")
    assert host.snapshot("src")["outputs"] == {"signal": 0.75}


def test_new_cable_gets_the_current_value_and_a_cut_gets_none(host: ModelHost) -> None:
    src, dst = _pair(host)
    src.emit_value("repo", "https://github.com/o/r")
    c = conn("src", "repo", "dst", "repo", "repo")
    assert host.connect(c) is True
    assert host.connect(c) is False  # the same cable again
    assert dst.seen == [("value", "repo", "https://github.com/o/r")]
    assert host.disconnect(c) is True
    assert host.disconnect(c) is False
    assert dst.seen[-1] == ("value", "repo", None)
    assert dst.read("repo") is None and not dst.connected("repo")


def test_an_input_takes_one_cable_and_a_new_one_replaces_it(host: ModelHost) -> None:
    src, dst = _pair(host)
    other = host.add_member("src2", "Source", Source).model
    src.emit_value("signal", 1.0)
    host.connect(conn("src", "signal", "dst", "signal", "signal"))
    host.connect(conn("src2", "signal", "dst", "signal", "signal"))
    # Replaced by an output with no value yet: the sink is told it has none.
    assert dst.seen == [("value", "signal", 1.0), ("value", "signal", None)]
    assert [c.src_member for c in host.bus.cables()] == ["src2"]
    other.emit_value("signal", 2.0)
    src.emit_value("signal", 3.0)  # no longer cabled
    assert dst.seen[-1] == ("value", "signal", 2.0)


def test_values_are_json_ready(host: ModelHost) -> None:
    src, dst = _pair(host)
    host.add_member("rx", "Rx", None)  # undeclared: holds cables, receives nothing
    host.connect(conn("src", "color", "rx", "color", "color"))
    src.emit_value("color", (255, 128, 0))
    assert host.snapshot("src")["outputs"]["color"] == [255, 128, 0]
    with pytest.raises(ValueError, match="JSON-ready"):
        src.emit_value("signal", object())


def test_when_fires_handlers_after_values_are_delivered(host: ModelHost) -> None:
    counter = host.add_member("c", "Counter", Counter, parameters={"STEP": "2"}).model
    rec = host.add_member("r", "Recorder", Recorder).model
    host.add_member("s", "Source", Source)
    host.connect(conn("c", "signal", "r", "signal", "signal"))
    host.connect(conn("c", "when", "r", "when", "when"))
    host.connect(conn("s", "when", "c", "when", "when"))
    host.bus.port("s").emit("when")
    assert counter.count == 2
    assert rec.seen == [("value", "signal", 2.0), ("when", "when", 2.0)]


def test_when_re_entry_on_the_same_output_is_ignored(host: ModelHost) -> None:
    whens: list[tuple[str, str]] = []
    host.on_when = lambda m, p: whens.append((m, p))
    src = host.add_member("s", "Source", Source).model
    host.connect(conn("s", "when", "s", "when", "when"))  # patched back to itself
    src.emit_when("when")
    assert whens == [("s", "when")]


def test_a_legacy_kind_is_seated_on_the_live_kind(host: ModelHost) -> None:
    _pair(host)
    assert host.connect(conn("src", "when", "dst", "when", "poll"))
    assert host.bus.cables()[0].kind == "when" == kinds.canonical_kind("poll")
    assert host.bus.records()[0]["kind"] == "when"


def test_cables_are_refused_like_on_the_canvas(host: ModelHost) -> None:
    _pair(host)
    with pytest.raises(RunnerError) as exc:
        host.connect(conn("src", "signal", "dst", "repo", "signal"))
    assert exc.value.code == E_CONFLICT and "repo pin" in exc.value.detail
    with pytest.raises(RunnerError) as exc:
        host.connect(conn("src", "laser", "dst", "signal", "signal"))
    assert exc.value.code == E_CONFLICT
    with pytest.raises(RunnerError) as exc:
        host.connect(conn("src", "signal", "ghost", "signal", "signal"))
    assert exc.value.code == E_UNKNOWN_MEMBER
    with pytest.raises(RunnerError) as exc:
        host.connect(conn("src", "signal", "dst", "signal", "laser"))
    assert exc.value.code == E_BAD_REQUEST
    assert host.bus.cables() == []


def test_one_sink_failing_does_not_stop_the_others(host: ModelHost) -> None:
    errors: list[tuple[str, str, str]] = []
    host.on_error = lambda m, code, detail: errors.append((m, code, detail))
    src, good = _pair(host)

    class Bad(Recorder):
        def on_value(self, pin: str, value: Any) -> None:
            raise RuntimeError("sink broke")

    host.add_member("bad", "Recorder", Bad)
    host.connect(conn("src", "signal", "bad", "signal", "signal"))
    host.connect(conn("src", "signal", "dst", "signal", "signal"))
    src.emit_value("signal", 1.0)
    assert good.seen == [("value", "signal", 1.0)]
    assert errors and errors[0][0] == "bad" and errors[0][1] == E_FAILED
    assert "sink broke" in host.member("bad").error
    assert host.member("bad").status == MEMBER_OK


def test_packets_are_copied_and_not_replayed(host: ModelHost) -> None:
    src, a = _pair(host)
    host.connect(conn("src", "json", "dst", "json", "json"))
    src.emit_json("json", {"event": "push", "body": {"n": 1}})  # no delivery: dropped
    assert a.seen == []
    src.emit_json("json", {"event": "push", "delivery": "d1", "body": {"n": 1}})
    packet = a.seen[-1][2]
    assert packet == {"event": "push", "delivery": "d1", "body": {"n": 1}}
    packet["body"]["n"] = 99  # a sink's copy is its own
    assert a.read("json")["body"]["n"] == 1
    late = host.add_member("late", "Recorder", Recorder).model
    host.connect(conn("src", "json", "late", "json", "json"))
    assert late.seen == []  # a new cable does not replay
    assert late.read("json")["delivery"] == "d1"


def test_port_refuses_calls_off_the_loop_thread(host: ModelHost, sched: Scheduler) -> None:
    src, _ = _pair(host)
    errors: list[BaseException] = []

    def off_loop() -> None:
        try:
            src.emit_value("signal", 1.0)
        except RuntimeError as exc:
            errors.append(exc)
        sched.stop()

    sched.call_soon(lambda: threading.Thread(target=off_loop).start())
    sched.run_until(lambda: bool(errors), timeout=2.0)
    assert errors and "loop thread" in str(errors[0])


# --- bus: addressing ---------------------------------------------------------


def test_addressing_posts_a_work_hash_per_sink_through_the_wire_contract(host: ModelHost, server: FakeServer) -> None:
    src = host.add_member("src", "Source", Source).model
    host.add_member("factory", "CursorCloudFactory", None)  # back-end-only: no model
    host.add_member("factory2", "CursorRemoteFactory", None)
    host.connect(conn("src", "task", "factory", "task", "task"))
    host.connect(conn("src", "task", "factory", "task", "task"))  # an addressing pair is cabled once
    host.connect(conn("src", "task", "factory2", "task", "task"))
    assert len(host.bus.cables()) == 2
    listener = server.client().pubsub()
    listener.subscribe("WORK:factory", "WORK:factory2")
    order_ids = src.emit_work("task", {"repo_url": "https://github.com/o/r", "title": "t"})
    assert len(order_ids) == 2
    client = server.client()
    first = load_work(client, f"WORK:{order_ids[0]}")
    assert first["input_id"] == "factory"
    assert first["graphtype"] == "CursorCloudFactory"
    assert first["graph"] == GRAPH
    assert first["output_id"] == "src"
    assert first["order_id"] == order_ids[0]
    assert load_work(client, f"WORK:{order_ids[1]}")["graphtype"] == "CursorRemoteFactory"
    channels = [ch for ch, _ in server.published]
    assert channels == ["WORK:factory", "WORK:factory2"]
    assert json.loads(server.published[0][1]) == {"key": f"WORK:{order_ids[0]}"}


def test_addressing_errors_match_the_canvas(host: ModelHost, server: FakeServer) -> None:
    src = host.add_member("src", "Source", Source).model
    with pytest.raises(WorkUnrouted, match="no TASK input"):
        src.emit_work("task", {"title": "t"})
    host.add_member("a", "F", None)
    host.add_member("b", "F", None)
    host.connect(conn("src", "task", "a", "task", "task"))
    host.connect(conn("src", "task", "b", "task", "task"))
    server.client().pubsub().subscribe("WORK:b")
    with pytest.raises(WorkUndelivered) as exc:
        src.emit_work("task", {"title": "t"})
    assert exc.value.input_id == "a"
    assert len(exc.value.delivered) == 1  # b still got its order


def test_address_sink_model_gets_the_work_hash_on_the_loop(host: ModelHost, sched: Scheduler) -> None:
    src = host.add_member("src", "Source", Source).model
    rec = host.add_member("stage", "Recorder", Recorder).model
    host.connect(conn("src", "task", "stage", "task", "task"))
    host.start()
    sub = host.member("stage").work_subscription
    assert sub is not None and sub.wait_ready(2.0)
    order_ids = src.emit_work("task", {"title": "hello", "repo_url": "r"})
    assert sched.run_until(lambda: rec.seen, timeout=2.0)
    kind, pin, fields = rec.seen[0]
    assert (kind, pin) == ("address", "task")
    assert fields["order_id"] == order_ids[0] and fields["title"] == "hello"
    assert rec.threads == {threading.get_ident()}
    host.stop_member("stage")
    assert host.member("stage").work_subscription is None


@pytest.mark.redis
def test_addressing_round_trip_on_a_real_redis(redis_client) -> None:
    import redis as redis_lib

    url = os.environ["REDIS_URL"]
    with Scheduler(redis_factory=lambda: redis_lib.Redis.from_url(url, decode_responses=True)) as sched:
        host = ModelHost(GRAPH, sched)
        src = host.add_member("src", "Source", Source).model
        rec = host.add_member("stage", "Recorder", Recorder).model
        host.connect(conn("src", "task", "stage", "task", "task"))
        host.start()
        assert host.member("stage").work_subscription.wait_ready(5.0)
        order_ids = src.emit_work("task", {"title": "real"})
        assert sched.run_until(lambda: rec.seen, timeout=5.0)
        assert rec.seen[0][2]["order_id"] == order_ids[0]
        assert redis_client.hgetall(f"WORK:{order_ids[0]}")["graphtype"] == "Recorder"
        host.stop()


# --- host: tick, timers, workers ---------------------------------------------


def test_tick_runs_only_for_models_that_ask(host: ModelHost, sched: Scheduler) -> None:
    ticker = host.add_member("t", "Ticker", Ticker).model
    still = host.add_member("s", "Still", Still).model
    host.start()
    sched.run_for(0.55)
    assert still.dts == []
    assert 3 <= len(ticker.dts) <= 6, ticker.dts
    assert all(0.08 <= dt < 0.2 for dt in ticker.dts), ticker.dts
    host.stop_member("t")
    n = len(ticker.dts)
    sched.run_for(0.25)
    assert len(ticker.dts) == n


def test_member_timers_and_workers_die_with_the_member(host: ModelHost, sched: Scheduler) -> None:
    model = host.add_member("c", "Counter", Counter).model
    hits: list[str] = []
    model.ctx.port.call_later(0.05, lambda: hits.append("timer"))
    model.ctx.port.call_later(0.01, lambda: hits.append("early"))
    release = threading.Event()
    model.ctx.port.submit(lambda: release.wait(2.0), on_done=lambda r: hits.append("worker"))
    sched.run_for(0.03)
    assert hits == ["early"]
    host.remove_member("c")
    release.set()
    sched.run_for(0.1)
    assert hits == ["early"]
    with pytest.raises(RuntimeError, match="closed"):
        model.ctx.port.call_later(0.01, lambda: None)


def test_a_failing_timer_is_reported_for_its_member(host: ModelHost, sched: Scheduler) -> None:
    errors: list[tuple[str, str, str]] = []
    host.on_error = lambda m, code, detail: errors.append((m, code, detail))
    model = host.add_member("c", "Counter", Counter).model

    def broken() -> None:
        raise RuntimeError("timer broke")

    model.ctx.port.call_later(0.0, broken)
    sched.run_for(0.05)
    assert errors and errors[0][:2] == ("c", E_FAILED) and "timer broke" in errors[0][2]


# --- host: lifecycle, actions, parameters, state ------------------------------


def test_start_runs_after_cables_are_seated_and_stop_runs_once(host: ModelHost) -> None:
    counter = host.add_member("c", "Counter", Counter).model
    rec = host.add_member("r", "Recorder", Recorder).model
    host.connect(conn("c", "signal", "r", "signal", "signal"))
    assert counter.started == 0
    host.start()
    host.start()  # already started: no second start()
    assert counter.started == 1
    assert rec.seen == [("value", "signal", 0.0)]  # emitted in start(), reached the sink
    host.stop()
    host.stop()
    assert counter.stopped == 1


def test_actions_and_view_inputs_round_trip(host: ModelHost) -> None:
    host.add_member("c", "Counter", Counter)
    host.add_member("x", "Mystery", None)
    host.start()
    assert host.call("c", "reset", {"to": 5}) == 5  # case ignored
    host.call("c", "NUDGE")
    assert host.snapshot("c")["state"] == {"count": 105}
    cases = [
        (("c", "LAUNCH", None), E_UNKNOWN_ACTION, "Actions: RESET, EXPLODE, nudge"),
        (("c", "RESET", {"to": "five"}), E_BAD_REQUEST, "must be int"),
        (("c", "EXPLODE", None), E_FAILED, "boom"),
        (("x", "RESET", None), E_NOT_RUNNING, "no_model"),
        (("ghost", "RESET", None), E_UNKNOWN_MEMBER, "ghost"),
    ]
    for args, code, text in cases:
        with pytest.raises(RunnerError) as exc:
            host.call(*args)
        assert exc.value.code == code, args
        assert text in exc.value.detail, exc.value.detail


def test_set_parameters(host: ModelHost) -> None:
    changed: list[str] = []
    host.on_changed = changed.append
    model = host.add_member("c", "Counter", Counter, parameters={"STEP": "1", "UNDECLARED": "x"}).model
    assert host.set_parameters("c", {"STEP": "3"}) == {"STEP": "3"}
    assert host.set_parameters("c", {"STEP": "3"}) == {}
    assert model.changed_params == [{"STEP": "3"}]
    assert "c" in changed
    assert host.snapshot("c")["parameters"] == {"STEP": "3"}
    with pytest.raises(RunnerError) as exc:
        host.set_parameters("c", {"NOPE": "1"})
    assert exc.value.code == E_BAD_REQUEST
    with pytest.raises(RunnerError) as exc:
        host.set_parameters("c", {})
    assert exc.value.code == E_BAD_REQUEST


def test_state_round_trips_through_json_into_a_new_host(host: ModelHost, sched: Scheduler) -> None:
    host.add_member("c", "Counter", Counter)
    host.start()
    host.call("c", "RESET", {"to": 9})
    published = json.loads(json.dumps(host.snapshot("c")["state"]))
    fresh = ModelHost(GRAPH, sched)
    member = fresh.add_member("c", "Counter", Counter, state=published)
    assert member.model.state() == {"count": 9}
    fresh.add_member("d", "Counter", Counter, state={})  # an empty snapshot is not an error
    assert fresh.snapshot("d")["state"] == {"count": 0}


def test_reload_keeps_state_and_cables_and_replays_inputs(host: ModelHost) -> None:
    src = host.add_member("s", "Source", Source).model
    old = host.add_member("c", "Counter", Counter, parameters={"STEP": "1"}).model
    rec = host.add_member("r", "Recorder", Recorder).model
    host.connect(conn("s", "when", "c", "when", "when"))
    host.connect(conn("c", "signal", "r", "signal", "signal"))
    host.start()
    host.set_parameters("c", {"STEP": "4"})
    src.emit_when("when")
    assert old.count == 4

    class CounterV2(Counter):
        def on_when(self, pin: str) -> None:
            self.count += 1000
            self.emit_value("signal", float(self.count))

    member, cut = host.reload_member("c", CounterV2)
    new = member.model
    assert isinstance(new, CounterV2) and new is not old
    assert cut == []
    assert old.stopped == 1 and new.started == 1
    assert new.count == 4 and new.parameters() == {"STEP": "4"}
    src.emit_when("when")
    assert new.count == 1004 and old.count == 4
    assert rec.read("signal") == 1004.0

    class NoSignal(Counter):
        pins = (PinSpec("when", "when", "in"),)

        def start(self) -> None:
            self.started += 1

    _, cut = host.reload_member("c", NoSignal)
    assert [c.dst_member for c in cut] == ["r"]
    assert rec.seen[-1] == ("value", "signal", None)


def test_models_that_break_the_contract_or_raise_are_error_members(host: ModelHost) -> None:
    errors: list[str] = []
    host.on_error = lambda m, code, detail: errors.append(detail)

    class NoState(NodeModel):
        node_name = "NoState"

    class Crashes(Counter):
        def __init__(self, ctx: ModelContext) -> None:
            raise RuntimeError("cannot build")

    assert host.add_member("a", "NoState", NoState).status == MEMBER_ERROR
    assert host.add_member("b", "Crashes", Crashes).status == MEMBER_ERROR
    assert host.add_member("c", "Empty", None).status == MEMBER_NO_MODEL
    assert "state() and restore() are required" in errors[0]
    assert "cannot build" in errors[1]
    host.start()  # nothing to start; nothing raises
    snap = host.snapshot("b")
    assert snap["status"] == MEMBER_ERROR and "cannot build" in snap["error"]
    with pytest.raises(RunnerError) as exc:
        host.add_member("a", "NoState", NoState)
    assert exc.value.code == E_CONFLICT


def test_remove_member_cuts_its_cables(host: ModelHost) -> None:
    src, dst = _pair(host)
    src.emit_value("signal", 1.0)
    host.connect(conn("src", "signal", "dst", "signal", "signal"))
    cut = host.remove_member("src")
    assert cut == [Cable("src", "signal", "dst", "signal", "signal")]
    assert dst.seen[-1] == ("value", "signal", None)
    assert host.bus.cables() == []
    with pytest.raises(RunnerError):
        host.member("src")


def test_bus_works_without_a_host() -> None:
    """The bus alone (no scheduler, no Redis) serves value and WHEN cables."""
    bus = HeadlessBus(GRAPH)
    rec_port = bus.add_member("r", "Recorder", Recorder.pins)
    src_port = bus.add_member("s", "Source", Source.pins)
    rec = Recorder(ModelContext(graph=GRAPH, member_id="r", port=rec_port))
    bus.set_sink("r", rec)
    bus.connect(conn("s", "signal", "r", "signal", "signal"))
    src_port.write("signal", 2.0)
    assert rec.seen == [("value", "signal", 2.0)]
    with pytest.raises(RuntimeError, match="no scheduler"):
        src_port.call_later(1.0, lambda: None)
