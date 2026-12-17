"""Frame-thread rules: offload delivery, the cable snapshot, and the log tail."""

from __future__ import annotations

import threading
import time

from samdesk_contracts import offload
from samdesk_ui import frame_pump


def _wait_pending(n: int = 1, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while offload.pending() < n and time.monotonic() < deadline:
        time.sleep(0.01)


def test_offload_runs_work_on_a_worker_and_delivers_on_drain() -> None:
    offload.reset()
    caller = threading.get_ident()
    seen: dict[str, object] = {}

    def work() -> int:
        seen["worker"] = threading.get_ident()
        return 7

    def done(value: int) -> None:
        seen["value"] = value
        seen["done_on"] = threading.get_ident()

    offload.submit(work, on_done=done)
    _wait_pending()
    assert "value" not in seen, "on_done must wait for drain()"
    assert offload.drain() == 1
    assert seen["value"] == 7
    assert seen["worker"] != caller
    assert seen["done_on"] == caller


def test_offload_errors_go_to_on_error() -> None:
    offload.reset()
    errors: list[BaseException] = []

    def boom() -> None:
        raise RuntimeError("no redis")

    offload.submit(boom, on_error=errors.append)
    _wait_pending()
    offload.drain()
    assert [str(e) for e in errors] == ["no redis"]


def test_reset_drops_results_from_before_the_reset() -> None:
    offload.reset()
    gate = threading.Event()
    seen: list[int] = []

    def slow() -> int:
        gate.wait(5)
        return 1

    offload.submit(slow, on_done=seen.append)
    offload.reset()
    gate.set()
    _wait_pending()
    time.sleep(0.05)
    offload.drain()
    assert seen == []


def test_frame_pump_tick_delivers_offload_results() -> None:
    frame_pump.reset()
    seen: list[str] = []
    offload.submit(lambda: "x", on_done=seen.append)
    _wait_pending()
    frame_pump.tick()
    assert seen == ["x"]
    frame_pump.reset()


def test_worker_threads_read_the_cable_snapshot_not_the_live_dicts() -> None:
    from samdesk_canvas.board.cables import CableGraph

    graph = CableGraph()
    live_calls: list[str] = []

    def live(src_pin: str) -> list[dict[str, str]]:
        live_calls.append(threading.current_thread().name)
        return [{"input_id": "m2", "graphtype": "TaskStage"}]

    graph._live_addressed_inputs = live  # type: ignore[method-assign]
    graph._frame_thread = threading.get_ident()
    graph._inputs_snapshot = {"a::work_order.out": ({"input_id": "m1", "graphtype": "X"},)}

    out: list[list[dict[str, str]]] = []
    worker = threading.Thread(
        target=lambda: out.append(graph.addressed_inputs("a::work_order.out")), name="listener"
    )
    worker.start()
    worker.join(5)
    assert out == [[{"input_id": "m1", "graphtype": "X"}]]
    assert live_calls == []

    assert graph.addressed_inputs("a::work_order.out") == [{"input_id": "m2", "graphtype": "TaskStage"}]
    assert live_calls == ["MainThread"]


def test_log_tail_reads_only_the_end_of_a_large_file(tmp_path) -> None:
    from samdesk_canvas.panels.supervisor import _TAIL_BYTES, SupervisorPanel

    log = tmp_path / "big.md"
    line = "x" * 99 + "\n"
    log.write_text(line * (3 * _TAIL_BYTES // len(line)) + "last error\n", encoding="utf-8")
    text = SupervisorPanel._tail_file(str(log), max_lines=5)
    lines = text.splitlines()
    assert lines[-1] == "last error"
    assert len(lines) == 5
    assert all(len(row) == 99 for row in lines[:-1]), "a cut first line must be dropped"


def test_redis_connect_sets_timeouts_by_default() -> None:
    from samdesk_contracts.supervisor_client import redis_connect

    client = redis_connect("redis://127.0.0.1:6390/0")
    kwargs = client.connection_pool.connection_kwargs
    assert kwargs["socket_connect_timeout"] > 0
    assert kwargs["socket_timeout"] > 0
    blocking = redis_connect("redis://127.0.0.1:6390/0", socket_timeout=None)
    assert blocking.connection_pool.connection_kwargs["socket_timeout"] is None
