"""Serve ``RUNNER:LIFECYCLE`` and ``RUNNER:BACKEND``, and watch the runners.

Three daemon threads beside the ``LAUNCHREQUEST`` consumer
(``stream_server.py``), all inside the Engine process:

- ``samdesk-supervisor-lifecycle``: waits until the start-up cleanup is done,
  boots the running set (``RunnerManager.boot``), then serves lifecycle
  requests in order.
- ``samdesk-supervisor-backend``: serves runners' back-end requests. It is a
  thread of its own because a lifecycle ``reload`` waits for the runner's
  answer, and the runner re-``ensure``s its back-ends while it reloads.
- ``samdesk-supervisor-runners``: ``RunnerManager.monitor_once`` on a timer
  (crash and hang detection, restarts).

Both streams are read as group ``supervisor``, pending entries first. Every
request gets exactly one reply on ``RUNNER:REPLY:<id>`` (``EXPIRE 60``) and is
then acknowledged. A request read after its deadline (entry id time plus
``timeout_ms``, against Redis ``TIME``) is answered ``expired`` and not run.
"""

from __future__ import annotations

import logging
import threading
from typing import Callable, Optional

import redis

from samdesk_contracts.runner import protocol as rp

from samdesk_engine.supervisor.runners import RequestFailed, RunnerManager, redis_now_ms

log = logging.getLogger("samdesk.supervisor")

MONITOR_INTERVAL_S = 0.5
_READ_BLOCK_MS = 500


def ensure_runner_groups(client) -> None:
    """Group ``supervisor`` on both request streams, from ``0``: a backlog left
    while no Supervisor read is answered (normally ``expired``), not skipped."""
    for stream in (rp.LIFECYCLE_STREAM, rp.BACKEND_STREAM):
        try:
            client.xgroup_create(stream, rp.SUPERVISOR_GROUP, id="0", mkstream=True)
        except redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise


class RunnerServer:
    def __init__(
        self,
        client,
        manager: RunnerManager,
        *,
        ready: Optional[threading.Event] = None,
        consumer_name: str = "supervisor-runners",
        monitor_interval: float = MONITOR_INTERVAL_S,
    ) -> None:
        """``ready`` is set once the start-up cleanup has finished; the running
        set is not booted before it."""
        self.client = client
        self.manager = manager
        self.consumer_name = consumer_name
        self.monitor_interval = monitor_interval
        self._ready = ready
        self._stop = threading.Event()
        self.booted = threading.Event()
        self._threads: list[threading.Thread] = []

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def start(self) -> None:
        if any(t.is_alive() for t in self._threads):
            return
        self._stop.clear()
        ensure_runner_groups(self.client)
        self._threads = [
            threading.Thread(target=self._lifecycle_loop, name="samdesk-supervisor-lifecycle", daemon=True),
            threading.Thread(target=self._backend_loop, name="samdesk-supervisor-backend", daemon=True),
            threading.Thread(target=self._monitor_loop, name="samdesk-supervisor-runners", daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def stop(self) -> None:
        self._stop.set()
        me = threading.current_thread()
        for thread in self._threads:
            if thread is not me and thread.is_alive():
                thread.join(timeout=10)

    # --- loops --------------------------------------------------------------

    def _wait(self, event: threading.Event) -> bool:
        while not self._stop.is_set():
            if event.wait(0.2):
                return True
        return False

    def _lifecycle_loop(self) -> None:
        if self._ready is not None and not self._wait(self._ready):
            return
        try:
            self.manager.boot()
        except Exception:
            log.exception("Booting the running set failed")
        self.booted.set()
        self._consume(rp.LIFECYCLE_STREAM, rp.LIFECYCLE, self._lifecycle)

    def _backend_loop(self) -> None:
        if not self._wait(self.booted):
            return
        self._consume(rp.BACKEND_STREAM, rp.BACKEND, self._backend)

    def _monitor_loop(self) -> None:
        if not self._wait(self.booted):
            return
        while not self._stop.is_set():
            try:
                self.manager.monitor_once()
            except Exception:
                log.exception("Runner monitor pass failed")
            self._stop.wait(self.monitor_interval)

    def _consume(self, stream: str, family: str, handler: Callable) -> None:
        consumer = f"{self.consumer_name}-{family}"
        while not self._stop.is_set():
            try:
                batch = self.client.xreadgroup(
                    rp.SUPERVISOR_GROUP, consumer, {stream: "0"}, count=10
                )
                if not any(entries for _s, entries in batch or ()):
                    batch = self.client.xreadgroup(
                        rp.SUPERVISOR_GROUP, consumer, {stream: ">"}, count=10, block=_READ_BLOCK_MS
                    )
            except redis.ResponseError as exc:
                if "NOGROUP" in str(exc):
                    try:
                        ensure_runner_groups(self.client)
                    except Exception:
                        self._stop.wait(0.5)
                    continue
                log.exception("xreadgroup %s failed", stream)
                self._stop.wait(0.5)
                continue
            except Exception as exc:
                log.warning("Reading %s failed: %s", stream, exc)
                self._stop.wait(0.5)
                continue
            for _stream, entries in batch or ():
                for entry_id, fields in entries:
                    if self._stop.is_set():
                        return  # unacked entries stay pending; they expire by deadline
                    self.serve(stream, family, entry_id, fields or {}, handler)

    # --- one request --------------------------------------------------------

    def serve(self, stream: str, family: str, entry_id: str, fields: dict, handler: Callable) -> None:
        """Parse, check the deadline, run, reply, acknowledge."""
        reply: Optional[rp.Reply] = None
        try:
            request = rp.parse_request(fields, family)
        except rp.ProtocolError as exc:
            request = None
            try:
                request_id = rp.check_request_id(fields.get("id"))
            except rp.ProtocolError:
                log.warning("Dropping %s %s with no usable id: %s", stream, entry_id, exc.detail)
            else:
                reply = rp.reply_error(request_id, exc.code, exc.detail)
                log.warning("Refused %s %s: %s %s", stream, entry_id, exc.code, exc.detail)
        if request is not None:
            reply = self._run(request, entry_id, handler)
        if reply is not None:
            try:
                key = rp.reply_key(reply.id)
                pipe = self.client.pipeline()
                pipe.xadd(key, reply.fields())
                pipe.expire(key, rp.REPLY_TTL_SEC)
                pipe.execute()
            except Exception:
                log.exception("Could not write the reply to %s %s", stream, entry_id)
        try:
            self.client.xack(stream, rp.SUPERVISOR_GROUP, entry_id)
        except Exception as exc:
            log.warning("xack %s %s failed: %s", stream, entry_id, exc)

    def _run(self, request: rp.Request, entry_id: str, handler: Callable) -> rp.Reply:
        try:
            now_ms = redis_now_ms(self.client)
            deadline_ms = rp.entry_ms(entry_id) + request.timeout_ms
            if rp.is_expired(entry_id, request.timeout_ms, now_ms):
                log.warning(
                    "%s %s for %s read %d ms after its deadline; not executed",
                    request.family,
                    request.op,
                    request.graph,
                    now_ms - deadline_ms,
                )
                return rp.reply_error(
                    request.id, rp.E_EXPIRED, "read after its deadline; not executed"
                )
            result = handler(request, deadline_ms=deadline_ms, now_ms=now_ms)
            log.info("%s %s %s -> %s", request.family, request.op, request.graph, result)
            return rp.reply_ok(request.id, result)
        except RequestFailed as exc:
            log.warning(
                "%s %s %s refused: %s %s", request.family, request.op, request.graph, exc.code, exc.detail
            )
            return rp.reply_error(request.id, exc.code, exc.detail)
        except Exception as exc:
            log.exception("%s %s %s failed", request.family, request.op, request.graph)
            return rp.reply_error(request.id, rp.E_FAILED, f"{type(exc).__name__}: {exc}")

    def _lifecycle(self, request: rp.Request, *, deadline_ms: int, now_ms: int):
        if request.op == "start":
            return self.manager.start(request.graph, bool(request.body.get("create", False)))
        if request.op == "stop":
            return self.manager.stop(request.graph, forget=bool(request.body.get("forget", False)))
        if request.op == "reload":
            return self.manager.reload(request.graph, deadline_ms=deadline_ms, now_ms=now_ms)
        raise RequestFailed(rp.E_BAD_REQUEST, f"unknown lifecycle op {request.op!r}")

    def _backend(self, request: rp.Request, *, deadline_ms: int, now_ms: int):
        body = request.body
        if request.op == "ensure":
            return self.manager.ensure_backend(
                request.graph, body["member_id"], body["endpoint"], dict(body["parameters"])
            )
        if request.op == "release":
            return self.manager.release_backend(request.graph, body["member_id"])
        raise RequestFailed(rp.E_BAD_REQUEST, f"unknown backend op {request.op!r}")
