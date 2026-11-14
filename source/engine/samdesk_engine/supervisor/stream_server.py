"""Stream consumer for LAUNCHREQUEST and KILLREQUEST, plus the lock heartbeat.

Three daemon threads inside the Engine process: the stream reader, the lock /
ALIVE heartbeat, and the exit reaper. None of them touches Dear PyGui.
"""

from __future__ import annotations

import logging
import threading
from typing import Callable, Optional

import redis

from samdesk_engine.supervisor.executor import (
    ExecutionEngine,
    NodeKillError,
    NodeLaunchError,
)
from samdesk_engine.supervisor.redis_bus import (
    ALIVE_TTL_SECONDS,
    CONSUMER_GROUP,
    KILLREQUEST_STREAM,
    LAUNCHREQUEST_STREAM,
    LOCK_REACQUIRED,
    LOCK_TAKEN,
    ensure_consumer_groups,
    heartbeat_lock,
    release_lock,
)

log = logging.getLogger("samdesk.supervisor")

_REAP_INTERVAL_S = 1.0
# Lock / ALIVE heartbeat cadence; also the retry cadence while Redis is down.
HEARTBEAT_INTERVAL_S = ALIVE_TTL_SECONDS / 2
# A handler that keeps failing is acked after this many deliveries so one
# poison message cannot pin the consumer. A crash before XACK stays pending
# and is retried on the next read.
_MAX_HANDLER_ATTEMPTS = 5


def _batch_has_messages(results) -> bool:
    for _stream_name, messages in results or ():
        if messages:
            return True
    return False


def iter_control_messages(results):
    """Yield ``(stream, msg_id, fields)`` with kills before launches.

    A graph switch writes ``KILLREQUEST`` and then ``LAUNCHREQUEST`` for the
    same BE type, and both often land in one read. Kills go first so the
    singleton can start the replacement instead of keeping the process that
    is about to stop. Order within each stream is preserved.
    """
    ranked = []
    for stream_name, messages in results or ():
        rank = 0 if stream_name == KILLREQUEST_STREAM else 1
        for msg_id, fields in messages:
            ranked.append((rank, stream_name, msg_id, fields))
    ranked.sort(key=lambda item: item[0])
    for _rank, stream_name, msg_id, fields in ranked:
        yield stream_name, msg_id, fields


class SupervisorServer:
    def __init__(
        self,
        redis: redis.Redis,
        engine: ExecutionEngine,
        *,
        consumer_name: str = "supervisor-be",
        owner: str = "",
        prepare: Optional[Callable[[], None]] = None,
        on_lock_lost: Optional[Callable[[], None]] = None,
    ) -> None:
        """``owner`` is the lock token the heartbeat refreshes (empty: no
        heartbeat, for tests). ``prepare`` runs on the stream thread before
        the first read. ``on_lock_lost`` runs on the heartbeat thread when
        another owner holds the lock."""
        self.redis = redis
        self.engine = engine
        self.consumer_name = consumer_name
        self.owner = owner
        self._prepare = prepare
        self._on_lock_lost = on_lock_lost
        self._stop = threading.Event()
        self._handler_attempts: dict[tuple[str, str], int] = {}
        self._thread: Optional[threading.Thread] = None
        self._heartbeat: Optional[threading.Thread] = None
        self._reaper: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        ensure_consumer_groups(self.redis)
        self._heartbeat = threading.Thread(
            target=self._heartbeat_loop, name="samdesk-supervisor-heartbeat", daemon=True
        )
        self._reaper = threading.Thread(
            target=self._reaper_loop, name="samdesk-supervisor-reaper", daemon=True
        )
        self._thread = threading.Thread(
            target=self._listen_loop, name="samdesk-supervisor-streams", daemon=True
        )
        if self.owner:
            self._heartbeat.start()
        self._reaper.start()
        self._thread.start()

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def stop(self) -> None:
        """Stop the threads. The lock and the processes are the caller's."""
        self._stop.set()
        me = threading.current_thread()
        for thread in (self._thread, self._heartbeat, self._reaper):
            if thread is not None and thread is not me and thread.is_alive():
                thread.join(timeout=3)

    def _heartbeat_loop(self) -> None:
        """Refresh the lock and ALIVE.

        Redis errors are retried on the next beat; they do not mean the lock
        is lost. A lock that expired with no other owner (an outage longer
        than the TTL, sleep, a debugger pause) is taken back with the same
        token and the back-ends keep running. Only another owner's token on
        the lock is a takeover: then ``on_lock_lost`` runs and this loop ends.
        """
        failing = False
        while not self._stop.is_set():
            try:
                status, holder = heartbeat_lock(self.redis, self.owner)
            except Exception as exc:
                if not failing:
                    log.warning(
                        "Heartbeat failed: %s (retrying every %.1fs; the "
                        "back-ends keep running)",
                        exc,
                        HEARTBEAT_INTERVAL_S,
                    )
                failing = True
            else:
                if failing:
                    log.info("Heartbeat reached Redis again")
                failing = False
                if self._stop.is_set():
                    if status == LOCK_REACQUIRED:
                        # Stopping, and the owner may already have released:
                        # do not leave a lock behind.
                        release_lock(self.redis, self.owner)
                    break
                if status == LOCK_TAKEN:
                    log.error(
                        "Lost the Supervisor lock: another Engine holds it (%s); "
                        "this Supervisor stops its back-ends",
                        holder,
                    )
                    self._stop.set()
                    if self._on_lock_lost is not None:
                        self._on_lock_lost()
                    break
                if status == LOCK_REACQUIRED:
                    log.warning(
                        "Supervisor lock %s had expired with no other owner "
                        "(Redis outage, sleep, or a pause longer than the TTL); "
                        "took it back and kept the back-ends running",
                        self.owner,
                    )
            self._stop.wait(HEARTBEAT_INTERVAL_S)

    def _reaper_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.engine.reap_exits()
            except Exception as exc:
                log.warning("Reaper failed: %s", exc)
            self._stop.wait(_REAP_INTERVAL_S)

    def _listen_loop(self) -> None:
        if self._prepare is not None:
            try:
                self._prepare()
            except Exception:
                log.exception("Supervisor start-up cleanup failed; consuming anyway")
        log.info("Supervisor stream consumer listening")
        while not self._stop.is_set():
            try:
                results = self._next_batch()
            except redis.ResponseError as exc:
                if "NOGROUP" in str(exc):
                    ensure_consumer_groups(self.redis)
                    continue
                log.exception("xreadgroup failed: %s", exc)
                self._stop.wait(0.5)
                continue
            except Exception as exc:
                log.exception("Stream read error: %s", exc)
                self._stop.wait(0.5)
                continue

            if not results:
                continue

            retry = False
            for stream_name, msg_id, fields in iter_control_messages(results):
                if self._stop.is_set():
                    # Unacked messages stay pending for the next consumer.
                    break
                key = (str(stream_name), str(msg_id))
                try:
                    self._handle_message(stream_name, fields)
                except Exception:
                    log.exception(
                        "Error handling %s message %s: %s",
                        stream_name,
                        msg_id,
                        fields,
                    )
                    attempts = self._handler_attempts.get(key, 0) + 1
                    self._handler_attempts[key] = attempts
                    if attempts >= _MAX_HANDLER_ATTEMPTS:
                        log.error(
                            "Dropping %s %s after %d failed deliveries",
                            stream_name,
                            msg_id,
                            attempts,
                        )
                        self._ack(stream_name, msg_id)
                        self._handler_attempts.pop(key, None)
                    else:
                        retry = True
                    continue
                self._handler_attempts.pop(key, None)
                self._ack(stream_name, msg_id)
            if retry:
                self._stop.wait(0.5)

    def _next_batch(self):
        """Pending deliveries first (``0``), then new ones (``>``).

        ``>`` never returns a message that was delivered and not acked. A
        crash between delivery and XACK used to lose that LAUNCH or KILL.
        """
        pending_ids = {
            LAUNCHREQUEST_STREAM: "0",
            KILLREQUEST_STREAM: "0",
        }
        pending = self.redis.xreadgroup(
            CONSUMER_GROUP,
            self.consumer_name,
            pending_ids,
            count=10,
        )
        if _batch_has_messages(pending):
            return pending
        return self.redis.xreadgroup(
            CONSUMER_GROUP,
            self.consumer_name,
            {
                LAUNCHREQUEST_STREAM: ">",
                KILLREQUEST_STREAM: ">",
            },
            count=10,
            block=500,
        )

    def _ack(self, stream_name: str, msg_id: str) -> None:
        try:
            self.redis.xack(stream_name, CONSUMER_GROUP, msg_id)
        except Exception as exc:
            log.warning("xack failed for %s %s: %s", stream_name, msg_id, exc)

    def _handle_message(self, stream_name: str, fields: dict) -> None:
        if stream_name == LAUNCHREQUEST_STREAM:
            node_endpoint = str(fields.get("node_endpoint") or "").strip()
            parameters = str(fields.get("parameters") or "")
            try:
                unique_id = self.engine.launch(node_endpoint, parameters=parameters)
                log.info("LAUNCHREQUEST %s -> unique_id=%s", node_endpoint, unique_id)
            except NodeLaunchError as exc:
                log.warning("LAUNCHREQUEST failed: %s", exc)
            return

        if stream_name == KILLREQUEST_STREAM:
            node_endpoint = str(fields.get("node_endpoint") or "").strip()
            unique_id = str(fields.get("unique_id") or "").strip()
            try:
                self.engine.kill(node_endpoint, unique_id)
                log.info("KILLREQUEST %s unique_id=%s OK", node_endpoint, unique_id)
            except NodeKillError as exc:
                log.warning("KILLREQUEST failed: %s", exc)
            return
