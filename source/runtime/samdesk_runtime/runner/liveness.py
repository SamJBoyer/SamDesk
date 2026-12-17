"""The runner's heartbeat and its two reasons to exit on its own.

One daemon thread with its own Redis client, so a busy or wedged loop still
beats and still exits:

- ``RUNNER:HB:<graph>`` (``protocol.Heartbeat``) every 5 s with ``EXPIRE 15``,
  the first beat at once.
- Redis unreachable for 20 s (``REDIS_DOWN_EXIT_SEC``): exit non-zero, as a
  back-end's ``NodeRuntime`` does. ``Redis down`` is logged once per outage.
- ``SUPERVISOR:ALIVE`` absent for 20 s: nobody owns this runner; exit.

:meth:`halt` stops beating under the same lock a beat holds, so a clean stop
can delete the heartbeat key without a late beat writing it back.
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from samdesk_contracts.runner import protocol as rp
from samdesk_contracts.supervisor_client import SUPERVISOR_ALIVE_KEY

log = logging.getLogger("samdesk.runner")

# How often the thread wakes to check Redis and SUPERVISOR:ALIVE between beats.
CHECK_SEC = 1.0
EXIT_REDIS_DOWN = 3
EXIT_NO_SUPERVISOR = 4


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Liveness:
    """Heartbeat thread. ``on_exit(code, reason)`` is called once, from this thread."""

    def __init__(
        self,
        graph: str,
        runner_id: str,
        client: Any,
        status: Callable[[], str],
        on_exit: Callable[[int, str], None],
        *,
        interval: float = rp.RUNNER_HEARTBEAT_INTERVAL_SEC,
        ttl: int = rp.RUNNER_HEARTBEAT_TTL_SEC,
        redis_down_exit: float = rp.REDIS_DOWN_EXIT_SEC,
        supervisor_grace: Optional[float] = rp.REDIS_DOWN_EXIT_SEC,
        check: float = CHECK_SEC,
    ) -> None:
        self.graph = graph
        self.runner_id = runner_id
        self.client = client
        self.status = status
        self.on_exit = on_exit
        self.interval = float(interval)
        self.ttl = int(ttl)
        self.redis_down_exit = float(redis_down_exit)
        # ``None``: never exit for a missing Supervisor (in-process tests).
        self.supervisor_grace = supervisor_grace
        self.check = float(check)
        self._lock = threading.Lock()
        self._halted = False
        self._wake = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._exited = False
        self.redis_down_since: Optional[float] = None
        self.beats = 0

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name=f"runner-{self.graph}-heartbeat", daemon=True)
        self._thread.start()

    def beat_now(self) -> None:
        """Ask for a beat at once (the status changed)."""
        self._wake.set()

    def halt(self) -> None:
        """Stop beating. Returns once no beat is in flight."""
        with self._lock:
            self._halted = True
        self._wake.set()

    def join(self, timeout: float = 2.0) -> None:
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def _beat(self) -> None:
        with self._lock:
            if self._halted:
                return
            key = rp.heartbeat_key(self.graph)
            fields = rp.Heartbeat(
                self.graph, self.runner_id, os.getpid(), socket.gethostname(), self.status(), utc_now()
            ).fields()
            pipe = self.client.pipeline()
            pipe.hset(key, mapping=fields)
            pipe.expire(key, self.ttl)
            pipe.execute()
            self.beats += 1

    def _exit(self, code: int, reason: str) -> None:
        if self._exited:
            return
        self._exited = True
        log.error("%s; exiting with code %d", reason, code)
        self.on_exit(code, reason)

    def _run(self) -> None:
        started = time.monotonic()
        next_beat = 0.0
        missing_since: Optional[float] = started
        last_status = ""
        while True:
            with self._lock:
                if self._halted:
                    return
            now = time.monotonic()
            try:
                status = self.status()
                if now >= next_beat or status != last_status:
                    self._beat()
                    last_status = status
                    next_beat = now + self.interval
                alive = bool(self.client.exists(SUPERVISOR_ALIVE_KEY))
                if self.redis_down_since is not None:
                    log.info("Redis is back after %.1f s", now - self.redis_down_since)
                self.redis_down_since = None
                if alive:
                    missing_since = None
                elif missing_since is None:
                    missing_since = now
                if (
                    self.supervisor_grace is not None
                    and missing_since is not None
                    and now - missing_since >= self.supervisor_grace
                ):
                    self._exit(
                        EXIT_NO_SUPERVISOR,
                        f"{SUPERVISOR_ALIVE_KEY} absent for {now - missing_since:.0f} s: no Supervisor owns this runner",
                    )
                    return
            except Exception as exc:  # noqa: BLE001 - any Redis failure
                if self.redis_down_since is None:
                    self.redis_down_since = now
                    log.error("Redis down: %s: %s", type(exc).__name__, exc)
                next_beat = 0.0
                if now - self.redis_down_since >= self.redis_down_exit:
                    self._exit(
                        EXIT_REDIS_DOWN,
                        f"Redis down for {now - self.redis_down_since:.0f} s",
                    )
                    return
            self._wake.wait(min(self.check, max(0.05, next_beat - time.monotonic())) if next_beat else self.check)
            self._wake.clear()
