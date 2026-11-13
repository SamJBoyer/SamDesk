"""Stream consumer for LAUNCHREQUEST and KILLREQUEST."""

from __future__ import annotations

import logging
import os
import threading
from typing import Optional

import redis

from samdesk_supervisor.engine import ExecutionEngine, NodeKillError, NodeLaunchError
from samdesk_supervisor.redis_bus import (
    ALIVE_TTL_SECONDS,
    CONSUMER_GROUP,
    KILLREQUEST_STREAM,
    LAUNCHREQUEST_STREAM,
    clear_supervisor_alive,
    ensure_consumer_groups,
    mark_supervisor_alive,
    refresh_supervisor_singleton,
    release_supervisor_singleton,
)

log = logging.getLogger("samdesk.supervisor")

_REAP_INTERVAL_S = 1.0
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
        singleton_owner: Optional[str] = None,
    ) -> None:
        self.redis = redis
        self.engine = engine
        self.consumer_name = consumer_name
        self.singleton_owner = singleton_owner or str(os.getpid())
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
        mark_supervisor_alive(self.redis)
        self._heartbeat = threading.Thread(
            target=self._heartbeat_loop, name="samdesk-supervisor-heartbeat", daemon=True
        )
        self._reaper = threading.Thread(
            target=self._reaper_loop, name="samdesk-supervisor-reaper", daemon=True
        )
        self._thread = threading.Thread(
            target=self._listen_loop, name="samdesk-supervisor-streams", daemon=True
        )
        self._heartbeat.start()
        self._reaper.start()
        self._thread.start()
        log.info("Supervisor stream consumer listening")

    def stop(self) -> None:
        self._stop.set()
        clear_supervisor_alive(self.redis)
        release_supervisor_singleton(self.redis, owner=self.singleton_owner)
        if self._thread:
            self._thread.join(timeout=3)
        if self._heartbeat:
            self._heartbeat.join(timeout=3)
        if self._reaper:
            self._reaper.join(timeout=3)

    def _heartbeat_loop(self) -> None:
        while not self._stop.is_set():
            try:
                mark_supervisor_alive(self.redis, ttl=ALIVE_TTL_SECONDS)
                if not refresh_supervisor_singleton(
                    self.redis, owner=self.singleton_owner
                ):
                    log.error("Lost supervisor singleton — shutting down")
                    self._stop.set()
                    break
            except Exception as exc:
                log.warning("Heartbeat failed: %s", exc)
            self._stop.wait(ALIVE_TTL_SECONDS / 2)

    def _reaper_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.engine.reap_exits()
            except Exception as exc:
                log.warning("Reaper failed: %s", exc)
            self._stop.wait(_REAP_INTERVAL_S)

    def _listen_loop(self) -> None:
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
