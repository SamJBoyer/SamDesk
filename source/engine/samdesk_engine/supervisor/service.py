"""The Supervisor as an Engine subsystem: one object, started and stopped with
the Engine.

``Supervisor.start()`` is quick and never waits on a child process. It
connects to Redis, takes the lock (``redis_bus.acquire_lock``, which also
writes ``SUPERVISOR:ALIVE``), sweeps a dead generation's keys
(``cleanup.sweep_stale_keys``), and starts the stream, heartbeat, and reaper
threads. The stream thread first waits out that generation's orphaned
processes (``cleanup.reap_orphans``), then reads ``LAUNCHREQUEST`` /
``KILLREQUEST``. A launch the canvas sends meanwhile waits in the stream.

When another live Engine holds the lock (a desktop canvas and the container
canvas on one Redis), this one stays in ``standby``: the UI runs, the stream
is left to the holder, and the reason is logged. ``start()`` can be called
again later (the Supervisor panel's start button) to retry.

The heartbeat keeps the lock. If the lock merely expired (Redis down longer
than the TTL, sleep, a debugger pause) and nobody else took it, the heartbeat
takes it back with the same token and nothing else changes: no cleanup, the
back-ends keep running. Redis errors alone are retried, never treated as a
loss. Only another owner's token on the lock is a takeover (``lost``): the
back-ends are stopped. The stale-state cleanup runs only in ``start()``.

``Supervisor.stop()`` stops the threads, stops every graph runner, then every
back-end this generation launched (``request_shutdown`` first, then the
process tree), and releases the lock and ALIVE if they are still ours.

Graph runners (``runners.py``, ``runner_server.py``; protocol in
``source/contracts/redis/runner.md``) are the second process type. Once the
start-up cleanup is done the running set (``graphs/RUNNING``) is started, and
``RUNNER:LIFECYCLE`` / ``RUNNER:BACKEND`` are served on their own threads.

Nothing here imports Dear PyGui, so tests and headless callers can use it.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Callable, Optional, Sequence

from samdesk_engine.supervisor.cleanup import (
    reap_orphans,
    sweep_runner_keys,
    sweep_stale_keys,
)
from samdesk_engine.supervisor.executor import ExecutionEngine
from samdesk_engine.supervisor.redis_bus import (
    connect_handles,
    owner_token,
    acquire_lock,
    release_lock,
)
from samdesk_engine.supervisor.runner_server import RunnerServer
from samdesk_engine.supervisor.runners import RestartPolicy, RunnerManager
from samdesk_engine.supervisor.stream_server import SupervisorServer

log = logging.getLogger("samdesk.supervisor")

STOPPED = "stopped"
RUNNING = "running"
STANDBY = "standby"
FAILED = "failed"
LOST = "lost"


class Supervisor:
    """Back-end process manager owned by one Engine process."""

    def __init__(
        self,
        redis_url: Optional[str] = None,
        *,
        graphs_dir: Optional[Path] = None,
        running_file: Optional[Path] = None,
        runner_command: Optional[Callable[[str], Sequence[str]]] = None,
        restart_policy: Optional[RestartPolicy] = None,
        runner_stop_grace: Optional[float] = None,
        runner_heartbeat_grace: Optional[float] = None,
        runner_monitor_interval: Optional[float] = None,
    ) -> None:
        """The keyword arguments configure graph runners (``RunnerManager``);
        the defaults are the production ones. ``runner_command(graph)``
        returns the argv (tests inject a stub runner)."""
        self.redis_url = redis_url
        self._runner_options = {
            "graphs_dir": graphs_dir,
            "running_file": running_file,
            "command": runner_command,
            "policy": restart_policy,
            "stop_grace": runner_stop_grace,
            "heartbeat_grace": runner_heartbeat_grace,
        }
        self._runner_monitor_interval = runner_monitor_interval
        self.runners: Optional[RunnerManager] = None
        self.runner_server: Optional[RunnerServer] = None
        self.state = STOPPED
        # Token on the lock while this Supervisor holds it; "" otherwise.
        self.owner = ""
        # Who held the lock when ``start`` found it taken.
        self.holder: Optional[str] = None
        self.client = None
        self.engine: Optional[ExecutionEngine] = None
        self.server: Optional[SupervisorServer] = None
        self._lock = threading.RLock()
        self._ready = threading.Event()

    @property
    def running(self) -> bool:
        return self.state == RUNNING

    def start(self) -> bool:
        """Take the lock and start consuming. Returns True when this Supervisor
        runs (or already ran); False on standby or failure. Never raises."""
        with self._lock:
            if self.state == RUNNING:
                return True
            if self.server is not None or self.engine is not None or self.runners is not None:
                # Left over from a generation that lost the lock.
                self._teardown()
            self._ready.clear()
            self.holder = None
            try:
                handles = connect_handles(self.redis_url)
            except Exception as exc:
                self.state = FAILED
                log.error("Supervisor not started: %s", exc)
                return False
            client = handles.client
            owner = owner_token()
            try:
                acquired, holder = acquire_lock(client, owner)
            except Exception:
                self.state = FAILED
                log.exception("Supervisor not started: could not take the lock")
                return False
            if not acquired:
                self.state = STANDBY
                self.holder = holder
                try:
                    client.close()
                except Exception:
                    pass
                log.warning(
                    "Supervisor lock is held by %s, another live Engine on %s. "
                    "This Engine runs the UI only; that Engine launches and stops "
                    "back-ends. Retry from the Supervisor panel's start button.",
                    holder,
                    handles.redis_url,
                )
                return False
            if holder:
                log.info("Took over the Supervisor lock from dead owner %s", holder)
            self.client = client
            self.owner = owner
            try:
                orphans = sweep_stale_keys(client)
                runner_orphans = sweep_runner_keys(client)
                self.engine = ExecutionEngine(client, owner=owner)
                self.runners = RunnerManager(
                    client, self.engine, redis_url=handles.redis_url, **self._runner_options
                )
                server = SupervisorServer(
                    client,
                    self.engine,
                    owner=owner,
                    prepare=lambda: self._settle(orphans, runner_orphans, server),
                    on_lock_lost=self._lock_lost,
                )
                self.server = server
                monitor = {}
                if self._runner_monitor_interval is not None:
                    monitor["monitor_interval"] = self._runner_monitor_interval
                self.runner_server = RunnerServer(
                    client, self.runners, ready=self._ready, **monitor
                )
                # Before the threads start, so a lock loss they report applies.
                self.state = RUNNING
                server.start()
                self.runner_server.start()
            except Exception:
                log.exception("Supervisor failed to start")
                self._teardown()
                self.state = FAILED
                return False
            log.info(
                "Supervisor running in Engine process (lock %s, Redis %s)",
                owner,
                handles.redis_url,
            )
            return True

    def _settle(self, orphans, runner_orphans, server: SupervisorServer) -> None:
        """Stream thread, before the first read: let the dead generation's
        processes on this host exit, killing the ones that do not. Its graph
        runners have no shutdown flag and are killed at once. Setting
        ``_ready`` lets the runner threads boot the running set."""
        if orphans:
            reap_orphans(orphans, stop_requested=lambda: server.stopped)
        if runner_orphans:
            reap_orphans(runner_orphans, grace=0, stop_requested=lambda: server.stopped)
        self._ready.set()

    def wait_ready(self, timeout: float = 10.0) -> bool:
        """Block until the stream consumer is reading and the running set has
        been started (tests, headless use)."""
        if not self._ready.wait(timeout):
            return False
        runner_server = self.runner_server
        return runner_server is None or runner_server.booted.wait(timeout)

    def runner_status(self) -> list[dict]:
        """Graph runners for ``supervisor_status``: graph, pid, alive, uptime,
        heartbeat age, member back-ends. Empty when this Supervisor is not
        running."""
        runners = self.runners
        if runners is None or self.state != RUNNING:
            return []
        return runners.status()

    def _lock_lost(self) -> None:
        """Heartbeat thread: another owner's token is on the lock (a real
        takeover, not an expiry). Stop our back-ends and keep out of its way."""
        # ``stop`` holds the lock while it joins this thread; do not wait on it.
        if not self._lock.acquire(blocking=False):
            return
        try:
            if self.state != RUNNING:
                return
            self.state = LOST
            if self.runner_server is not None:
                self.runner_server.stop()
            if self.runners is not None:
                try:
                    self.runners.kill_processes()
                except Exception:
                    log.exception("Stopping graph runners after lock loss failed")
            if self.engine is not None:
                try:
                    self.engine.close()
                except Exception:
                    log.exception("kill_all after lock loss failed")
            self.owner = ""
        finally:
            self._lock.release()

    def stop(self) -> None:
        """Stop the threads and every back-end, then release the lock. Idempotent."""
        with self._lock:
            if self.server is None and self.engine is None and self.runners is None:
                self.state = STOPPED
                return
            log.info("Supervisor stopping")
            self._teardown()
            self.state = STOPPED

    def _teardown(self) -> None:
        server, engine, owner = self.server, self.engine, self.owner
        runner_server, runners = self.runner_server, self.runners
        self.server = None
        self.engine = None
        self.runner_server = None
        self.runners = None
        if server is not None:
            server.stop()
        if runner_server is not None:
            runner_server.stop()
        if runners is not None and self.state != LOST:
            # Runners first: they are clients of the back-ends.
            try:
                runners.close()
            except Exception:
                log.exception("Stopping graph runners on Supervisor stop failed")
        if engine is not None:
            try:
                engine.close()
            except Exception:
                log.exception("kill_all on Supervisor stop failed")
        if owner:
            release_lock(self.client, owner)
        self.owner = ""
        self._ready.clear()
