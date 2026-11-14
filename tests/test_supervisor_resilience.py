"""In-Engine Supervisor robustness (docs/bugs/in_engine_supervisor_review_leftovers.md).

Real Redis on the fenced test port and real child processes:

1. A lock that merely expired is taken back with the same token and the
   back-ends keep running; Redis errors are retried, not treated as a loss;
   only another owner's token is a takeover. Cleanup runs only on start.
2. The Supervisor panel's "send" starts the Supervisor on an offload worker.
3. A start in flight when ``stop_services`` runs does not leave a Supervisor.
4. ``Engine.shutdown`` stops services even when earlier steps raise; an
   ``atexit`` hook stops them when shutdown never ran.
5. Stopping a back-end also stops the children it started, even when the
   back-end itself has already exited.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import redis as redis_lib
from samdesk_contracts import BeSpec, SupervisorClient
from samdesk_contracts.node_runtime import pid_is_alive, shutdown_key
from samdesk_contracts.supervisor_client import (
    RUNNINGNODES_PREFIX,
    SUPERVISOR_ALIVE_KEY,
    SUPERVISOR_SINGLETON_KEY,
)
from samdesk_engine.supervisor import Supervisor, redis_bus, service, stream_server
from samdesk_engine.supervisor.executor import ExecutionEngine
from samdesk_engine.supervisor.process_registry import (
    ProcessRegistry,
    kill_pid_tree,
    launch_spec,
)

pytestmark = pytest.mark.redis

SLEEPER = [sys.executable, "-c", "import time; time.sleep(120)"]
FOREIGN = "some-other-host:1:cafe"


def _wait(predicate, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return bool(predicate())


@pytest.fixture
def sleeper_backend(monkeypatch):
    spec = BeSpec(name="Sleeper", argv=list(SLEEPER))
    monkeypatch.setattr(
        "samdesk_engine.supervisor.executor.discover_backends",
        lambda: {"Sleeper": spec},
    )
    return spec


@pytest.fixture
def fast_heartbeat(monkeypatch):
    monkeypatch.setattr(stream_server, "HEARTBEAT_INTERVAL_S", 0.1)


@pytest.fixture
def running(redis_client, sleeper_backend, fast_heartbeat, monkeypatch):
    """A running Supervisor with one Sleeper BE. Yields (supervisor, uid, pid, sweeps)."""
    sweeps: list[int] = []
    real_sweep = service.sweep_stale_keys

    def counting_sweep(client, **kwargs):
        sweeps.append(1)
        return real_sweep(client, **kwargs)

    monkeypatch.setattr(service, "sweep_stale_keys", counting_sweep)
    supervisor = Supervisor()
    try:
        assert supervisor.start()
        assert supervisor.wait_ready(10)
        SupervisorClient().launch_node("Sleeper", parameters={"MEMBER_ID": "m1"})

        def hashes():
            return list(redis_client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*"))

        assert _wait(lambda: len(hashes()) == 1)
        (key,) = hashes()
        uid = redis_client.hget(key, "unique_id")
        pid = int(redis_client.hget(key, "PID"))
        assert pid_is_alive(pid)
        yield supervisor, uid, pid, sweeps
    finally:
        supervisor.stop()


class _Outage:
    """Makes the heartbeat's Redis call fail while ``down`` is set."""

    def __init__(self, monkeypatch) -> None:
        self.down = threading.Event()
        self.calls_while_down = 0
        real = stream_server.heartbeat_lock

        def heartbeat(client, owner, **kwargs):
            if self.down.is_set():
                self.calls_while_down += 1
                raise redis_lib.ConnectionError("Redis is down (test)")
            return real(client, owner, **kwargs)

        monkeypatch.setattr(stream_server, "heartbeat_lock", heartbeat)


# --- 1. lock expiry vs takeover ---------------------------------------------


def test_heartbeat_lock_statuses(redis_client) -> None:
    owner = redis_bus.owner_token()
    try:
        assert redis_bus.acquire_lock(redis_client, owner) == (True, None)
        assert redis_bus.heartbeat_lock(redis_client, owner) == (redis_bus.LOCK_HELD, owner)

        redis_client.delete(SUPERVISOR_SINGLETON_KEY, SUPERVISOR_ALIVE_KEY)
        assert redis_bus.heartbeat_lock(redis_client, owner) == (
            redis_bus.LOCK_REACQUIRED,
            owner,
        )
        assert redis_client.get(SUPERVISOR_SINGLETON_KEY) == owner
        assert redis_client.get(SUPERVISOR_ALIVE_KEY) == owner
        assert 0 < redis_client.ttl(SUPERVISOR_SINGLETON_KEY) <= redis_bus.LOCK_TTL_SECONDS

        redis_client.set(SUPERVISOR_SINGLETON_KEY, FOREIGN, ex=10)
        assert redis_bus.heartbeat_lock(redis_client, owner) == (
            redis_bus.LOCK_TAKEN,
            FOREIGN,
        )
        # A takeover leaves the new holder's lock alone.
        assert redis_client.get(SUPERVISOR_SINGLETON_KEY) == FOREIGN
    finally:
        redis_bus.release_lock(redis_client, owner)


def test_expired_lock_is_taken_back_and_backends_keep_running(
    running, redis_client, caplog
) -> None:
    supervisor, uid, pid, sweeps = running
    owner = supervisor.owner
    caplog.set_level(logging.WARNING, logger="samdesk.supervisor")

    # The lock expired (outage > TTL, sleep, debugger pause); nobody took it.
    redis_client.delete(SUPERVISOR_SINGLETON_KEY, SUPERVISOR_ALIVE_KEY)
    assert _wait(lambda: redis_client.get(SUPERVISOR_SINGLETON_KEY) == owner, 5)
    assert redis_client.get(SUPERVISOR_ALIVE_KEY) == owner
    assert SupervisorClient().backend_ok()

    time.sleep(0.5)  # a few more beats
    assert supervisor.state == service.RUNNING
    assert supervisor.owner == owner
    assert pid_is_alive(pid)
    # No start-up cleanup against our own live back-end.
    assert sweeps == [1]
    assert redis_client.exists(f"{RUNNINGNODES_PREFIX}{uid}")
    assert redis_client.get(shutdown_key(uid)) is None
    assert "had expired with no other owner" in caplog.text
    assert "another Engine holds it" not in caplog.text


def test_redis_outage_is_retried_and_the_lock_taken_back(
    running, redis_client, monkeypatch
) -> None:
    supervisor, uid, pid, sweeps = running
    owner = supervisor.owner
    outage = _Outage(monkeypatch)

    outage.down.set()
    # Longer than the TTL, simulated: the keys expire while Redis is "down".
    redis_client.delete(SUPERVISOR_SINGLETON_KEY, SUPERVISOR_ALIVE_KEY)
    assert _wait(lambda: outage.calls_while_down >= 3, 5)
    assert supervisor.state == service.RUNNING
    assert pid_is_alive(pid)

    outage.down.clear()
    assert _wait(lambda: redis_client.get(SUPERVISOR_SINGLETON_KEY) == owner, 5)
    assert redis_client.get(SUPERVISOR_ALIVE_KEY) == owner
    assert supervisor.state == service.RUNNING
    assert pid_is_alive(pid)
    assert sweeps == [1]
    assert redis_client.get(shutdown_key(uid)) is None


def test_a_rival_that_took_the_lock_during_an_outage_is_a_takeover(
    running, redis_client, monkeypatch, caplog
) -> None:
    supervisor, _uid, pid, _sweeps = running
    outage = _Outage(monkeypatch)
    caplog.set_level(logging.ERROR, logger="samdesk.supervisor")

    outage.down.set()
    redis_client.set(SUPERVISOR_SINGLETON_KEY, FOREIGN, ex=10)
    assert _wait(lambda: outage.calls_while_down >= 2, 5)
    assert supervisor.state == service.RUNNING

    outage.down.clear()
    assert _wait(lambda: supervisor.state == service.LOST, 5)
    assert _wait(lambda: not pid_is_alive(pid), 10)
    assert "another Engine holds it" in caplog.text
    supervisor.stop()
    assert redis_client.get(SUPERVISOR_SINGLETON_KEY) == FOREIGN


# --- 2. "send" starts the Supervisor off the frame thread ---------------------


@pytest.mark.canvas
def test_send_starts_the_supervisor_on_a_worker(
    tmp_path: Path, artifacts_dir: Path, fast_polling: None, monkeypatch
) -> None:
    import dearpygui.dearpygui as dpg
    from samdesk_canvas.panels.supervisor import live_panel
    from samdesk_canvas.testing import CanvasHarness
    from samdesk_ui import frame_pump

    frame_pump.reset()
    canvas = CanvasHarness(
        graph_path=tmp_path / "graph.json",
        artifacts_dir=artifacts_dir,
        supervisor_panel=True,
    )
    canvas.boot()
    try:
        panel = live_panel()
        assert panel is not None
        frame_thread = threading.current_thread()
        alive = {"ok": False}
        calls: list[tuple[str, threading.Thread]] = []
        gate = threading.Event()

        def ensure() -> bool:
            calls.append(("ensure", threading.current_thread()))
            gate.wait(5)
            alive["ok"] = True
            return True

        def launch(name, parameters=""):
            calls.append((f"launch {name}", threading.current_thread()))
            return "1-0"

        monkeypatch.setattr(panel.host, "ensure_supervisor", ensure, raising=False)
        monkeypatch.setattr(panel.client, "backend_ok", lambda: alive["ok"])
        monkeypatch.setattr(panel.client, "launch_node", launch)
        monkeypatch.setattr(panel, "_selected_catalog_name", lambda: "Sleeper")

        panel._on_send()
        # The click returned while the start is still blocked on the worker.
        assert not gate.is_set()
        assert _wait(lambda: len(calls) == 1, 5)
        gate.set()

        log_tag = "supervisor_panel_window::log"

        def logged() -> str:
            canvas.pump(1)
            return str(dpg.get_value(log_tag) or "")

        assert _wait(lambda: "LAUNCHREQUEST Sleeper -> 1-0" in logged(), 10)
        assert [name for name, _ in calls] == ["ensure", "launch Sleeper"]
        assert all(thread is not frame_thread for _, thread in calls)
        assert "Backend running" in logged()
    finally:
        canvas.shutdown()
        frame_pump.reset()


# --- 3. a start racing shutdown ---------------------------------------------


def test_a_start_in_flight_during_stop_services_does_not_survive(
    redis_client, sleeper_backend, monkeypatch
) -> None:
    from samdesk_engine import Engine

    entered = threading.Event()
    release = threading.Event()
    real_start = Supervisor.start

    def slow_start(self):
        entered.set()
        release.wait(5)
        return real_start(self)

    monkeypatch.setattr(Supervisor, "start", slow_start)
    engine = Engine([], start_supervisor=True)
    result: dict[str, bool] = {}
    worker = threading.Thread(target=lambda: result.update(ok=engine.ensure_supervisor()))
    worker.start()
    try:
        assert entered.wait(5)
        engine.stop_services()
        release.set()
        worker.join(10)
        assert result == {"ok": False}
        assert engine.supervisor is not None
        assert engine.supervisor.state == service.STOPPED
        assert redis_client.get(SUPERVISOR_SINGLETON_KEY) is None
        assert redis_client.get(SUPERVISOR_ALIVE_KEY) is None
        # Once closing, a new start is refused outright.
        assert not engine.ensure_supervisor()
        assert redis_client.get(SUPERVISOR_SINGLETON_KEY) is None
    finally:
        release.set()
        worker.join(10)
        engine.stop_services()


# --- 4. shutdown backstops --------------------------------------------------


def test_shutdown_stops_services_even_when_cleanup_raises(
    redis_client, sleeper_backend, monkeypatch
) -> None:
    from samdesk_engine import Engine, engine as engine_module

    engine = Engine([], start_supervisor=True)
    engine.start_services()
    try:
        assert engine.supervisor.running
        # Pretend a context exists, and make an earlier shutdown step raise.
        engine._context = True
        monkeypatch.setattr(engine_module.dpg, "destroy_context", lambda: None)

        def boom() -> None:
            raise RuntimeError("frame_pump.reset failed (test)")

        monkeypatch.setattr(engine_module.frame_pump, "reset", boom)
        with pytest.raises(RuntimeError):
            engine.shutdown()
        assert engine.supervisor.state == service.STOPPED
        assert redis_client.get(SUPERVISOR_SINGLETON_KEY) is None
        assert not engine._atexit_registered
    finally:
        engine.stop_services()
    # Idempotent: the atexit body and a second stop are harmless.
    engine._stop_services_at_exit()
    engine.stop_services()


_ATEXIT_SCRIPT = r"""
import sys, time
from samdesk_contracts import BeSpec, SupervisorClient
from samdesk_contracts.supervisor_client import RUNNINGNODES_PREFIX, redis_connect, resolve_redis_url
import samdesk_engine.supervisor.executor as executor
spec = BeSpec(name="Sleeper", argv=[sys.executable, "-c", "import time; time.sleep(120)"])
executor.discover_backends = lambda: {"Sleeper": spec}
from samdesk_engine import Engine
engine = Engine([], start_supervisor=True)
engine.start_services()
assert engine.supervisor.wait_ready(10)
SupervisorClient().launch_node("Sleeper", parameters={"MEMBER_ID": "m1"})
client = redis_connect(resolve_redis_url(None))
deadline = time.time() + 10
while time.time() < deadline:
    keys = list(client.scan_iter(match=RUNNINGNODES_PREFIX + "*"))
    if keys:
        print("PID", client.hget(keys[0], "PID"), flush=True)
        break
    time.sleep(0.05)
# Exit without Engine.shutdown(): only the atexit hook stops the Supervisor.
sys.exit(0)
"""


def test_atexit_stops_the_supervisor_when_shutdown_never_ran(redis_client) -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    proc = subprocess.run(
        [sys.executable, "-c", _ATEXIT_SCRIPT],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    pids = [int(line.split()[1]) for line in proc.stdout.splitlines() if line.startswith("PID")]
    assert pids, proc.stdout + proc.stderr
    # Released by the hook, not left to the 10 s TTL.
    assert redis_client.get(SUPERVISOR_SINGLETON_KEY) is None
    assert redis_client.get(SUPERVISOR_ALIVE_KEY) is None
    assert not list(redis_client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*"))
    assert _wait(lambda: not pid_is_alive(pids[0]), 10)


# --- 5. process-tree kill ---------------------------------------------------


def _parent_argv(pid_file: Path, *, linger: float) -> list[str]:
    """A BE that starts a long-lived child, records its pid, then lingers."""
    code = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        f"time.sleep({linger})\n"
    )
    return [sys.executable, "-c", code]


def _grandchild_pid(pid_file: Path) -> int:
    assert _wait(lambda: pid_file.exists() and pid_file.read_text().strip() != "", 15)
    return int(pid_file.read_text())


@pytest.fixture
def reap_pids():
    pids: list[int] = []
    yield pids
    for pid in pids:
        if pid_is_alive(pid):
            try:
                kill_pid_tree(pid, grace_seconds=0.1)
            except Exception:
                pass


def test_stop_kills_children_left_by_a_backend_that_already_exited(
    tmp_path: Path, reap_pids
) -> None:
    pid_file = tmp_path / "grandchild.pid"
    spec = BeSpec(name="Spawner", argv=_parent_argv(pid_file, linger=0))
    entry = launch_spec(spec, unique_id="u-spawner", parameters="")
    grandchild = _grandchild_pid(pid_file)
    reap_pids.append(grandchild)
    assert entry.process.wait(timeout=15) == 0
    assert pid_is_alive(grandchild)

    registry = ProcessRegistry()
    registry.store(entry)
    registry.stop("u-spawner", grace_seconds=0.5)
    assert _wait(lambda: not pid_is_alive(grandchild), 10)


def test_stop_kills_a_live_backend_and_its_children(tmp_path: Path, reap_pids) -> None:
    pid_file = tmp_path / "grandchild.pid"
    spec = BeSpec(name="Spawner", argv=_parent_argv(pid_file, linger=120))
    entry = launch_spec(spec, unique_id="u-spawner", parameters="")
    reap_pids.append(entry.pid)
    grandchild = _grandchild_pid(pid_file)
    reap_pids.append(grandchild)

    registry = ProcessRegistry()
    registry.store(entry)
    registry.stop("u-spawner", grace_seconds=0.3)
    assert not entry.alive
    assert _wait(lambda: not pid_is_alive(grandchild), 10)


def test_reaping_an_exited_backend_stops_what_it_left(
    tmp_path: Path, redis_client, monkeypatch, reap_pids
) -> None:
    pid_file = tmp_path / "grandchild.pid"
    spec = BeSpec(name="Spawner", argv=_parent_argv(pid_file, linger=0))
    monkeypatch.setattr(
        "samdesk_engine.supervisor.executor.discover_backends", lambda: {"Spawner": spec}
    )
    engine = ExecutionEngine(redis_client)
    try:
        engine.launch("Spawner")
        grandchild = _grandchild_pid(pid_file)
        reap_pids.append(grandchild)
        assert _wait(lambda: engine.reap_exits() == 1, 15)
        assert _wait(lambda: not pid_is_alive(grandchild), 10)
    finally:
        engine.close()


def test_kill_pid_tree_reaches_children_when_the_root_exits_during_grace(
    tmp_path: Path, reap_pids
) -> None:
    """An earlier Engine's orphan (no job of ours): the root exits on its own
    during the grace period and leaves a child."""
    pid_file = tmp_path / "grandchild.pid"
    kwargs: dict = {}
    if sys.platform != "win32":
        kwargs["start_new_session"] = True
    root = subprocess.Popen(_parent_argv(pid_file, linger=1.0), **kwargs)
    reap_pids.append(root.pid)
    grandchild = _grandchild_pid(pid_file)
    reap_pids.append(grandchild)
    assert root.poll() is None

    kill_pid_tree(root.pid, grace_seconds=3.0)
    root.wait(timeout=10)
    assert _wait(lambda: not pid_is_alive(grandchild), 10)
