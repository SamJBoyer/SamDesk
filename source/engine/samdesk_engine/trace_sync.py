"""Trace sync: files agent traces and logs from Redis under ``metrics/Traces``.

CursorCloudFactory and CursorRemoteFactory publish ``AGENTTRACE`` / ``AGENTLOG`` on the
trace DB (``samdesk_contracts.trace``). This thread reads both streams with
the ``TRACE_SYNC_GROUP`` consumer group under one stable consumer name, so a
restarted engine first re-reads what it had not acknowledged and then picks
up where it stopped. Delivery is at least once: a crash between the append and
the XACK can repeat a line. An entry is acknowledged only after its line is
on disk.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Mapping, Optional

from samdesk_contracts.trace import (
    LOG_STREAM,
    TRACE_STREAM,
    TRACE_SYNC_GROUP,
    append_line,
    find_trace,
    log_path,
    trace_path,
    trace_redis,
)

log = logging.getLogger("samdesk.engine.trace_sync")

CONSUMER = "engine"
BATCH = 200
BLOCK_MS = 1000
RETRY_SEC = 5.0
STREAMS = (TRACE_STREAM, LOG_STREAM)


class TraceSync:
    """``start()`` runs ``sync_once`` on a daemon thread until ``stop()``."""

    def __init__(self, *, client: Any = None, consumer: str = CONSUMER) -> None:
        self._client = client
        self.consumer = consumer
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._groups_ready = False
        # "0" re-reads this consumer's unacknowledged entries; ">" reads new ones.
        self._cursor = {stream: "0" for stream in STREAMS}
        self._paths: dict[str, Path] = {}
        self._failing = False

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="trace-sync", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout)

    def sync_once(self, block_ms: Optional[int] = None) -> int:
        """File one batch from both streams. Returns the entries filed."""
        client = self._redis()
        if not self._groups_ready:
            self._ensure_groups(client)
        reading_new = all(cursor == ">" for cursor in self._cursor.values())
        try:
            replies = client.xreadgroup(
                TRACE_SYNC_GROUP,
                self.consumer,
                dict(self._cursor),
                count=BATCH,
                block=block_ms if reading_new else None,
            )
        except Exception as exc:
            if "NOGROUP" in str(exc):
                self._groups_ready = False
            raise
        seen = {stream: False for stream in STREAMS}
        filed = 0
        for stream, entries in replies or ():
            for entry_id, fields in entries:
                seen[stream] = True
                try:
                    self._file(stream, fields or {})
                except OSError:
                    self._cursor = {name: "0" for name in STREAMS}
                    raise
                client.xack(stream, TRACE_SYNC_GROUP, entry_id)
                filed += 1
        caught_up = False
        for stream in STREAMS:
            if self._cursor[stream] == "0" and not seen[stream]:
                self._cursor[stream] = ">"
                caught_up = True
        if caught_up and not filed:
            return self.sync_once(block_ms)
        return filed

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.sync_once(BLOCK_MS)
                if self._failing:
                    self._failing = False
                    log.info("trace sync resumed")
            except Exception as exc:  # noqa: BLE001 — Redis down retries, never stops the UI
                if not self._failing:
                    self._failing = True
                    log.warning("trace sync paused: %s", exc)
                self._stop.wait(RETRY_SEC)

    def _redis(self) -> Any:
        return self._client if self._client is not None else trace_redis()

    def _ensure_groups(self, client: Any) -> None:
        for stream in STREAMS:
            try:
                client.xgroup_create(stream, TRACE_SYNC_GROUP, id="0", mkstream=True)
            except Exception as exc:
                if "BUSYGROUP" not in str(exc):
                    raise
        self._groups_ready = True

    def _trace_file(self, fields: Mapping[str, str]) -> Path:
        agent_id = str(fields.get("agent_id") or "")
        path = self._paths.get(agent_id)
        if path is None:
            path = find_trace(agent_id) or trace_path(
                agent_id=agent_id,
                graph=str(fields.get("graph") or ""),
                issue=str(fields.get("issue") or ""),
            )
            self._paths[agent_id] = path
        return path

    def _file(self, stream: str, fields: Mapping[str, str]) -> None:
        if not fields.get("agent_id"):
            return
        path = self._trace_file(fields)
        if stream == TRACE_STREAM:
            record = str(fields.get("record") or "")
            if record:
                append_line(path, record)
            return
        line = str(fields.get("line") or "")
        if line:
            ts = fields.get("ts") or ""
            level = fields.get("level") or "INFO"
            node = fields.get("node") or "?"
            append_line(log_path(path), f"{ts} [{level}] {node}: {line}")
