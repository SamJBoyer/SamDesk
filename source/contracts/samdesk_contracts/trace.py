"""Agent-run traces: written to Redis, filed as one JSONL per cloud agent.

Session logs are for operating SamDesk and keep one short line per event. A
trace is the whole record of one agent run: the prompt, every assistant block,
whole thinking blocks, and tool calls with their arguments and results.

Writers (CursorCloudFactory, CursorRemoteFactory) publish to the trace DB (``TRACE_DB``, db 1
of the ``REDIS_URL`` server) so several readers can follow a run and a
``DEV_FLUSH_MODE`` flush of the bus DB does not lose it:

* ``AGENTTRACE`` stream — one entry per record: ``agent_id``, ``graph``,
  ``issue``, ``record`` (the JSON line below). ``MAXLEN ~ TRACE_STREAM_MAXLEN``.
* ``AGENTLOG`` stream — the short per-agent session lines: ``agent_id``,
  ``node``, ``graph``, ``issue``, ``ts``, ``level``, ``line``.
  ``MAXLEN ~ LOG_STREAM_MAXLEN``.
* ``TRACEMETA:<agent_id>`` hash — ``graph``, ``issue``, ``node``; expires after
  ``TRACE_META_TTL_SEC``. A backend that reattaches after a restart reads it.

The Engine's trace-sync thread (``samdesk_engine.trace_sync``) reads both
streams with the ``TRACE_SYNC_GROUP`` consumer group and files them::

    metrics/
      Traces/
        <graph>/              # stem of the graph file that dispatched the order
          issue-<n>/          # or no-issue/
            <agent_id>.jsonl  # AGENTTRACE records
            <agent_id>.log    # AGENTLOG lines: "<ts> [<level>] <node>: <line>"

``<graph>`` is ``no-graph`` when the order did not say. Traces sit outside the
timestamp session folders, so a restart appends to the file the launch
created; ``find_trace`` locates it by agent id. While Redis is unreachable a
writer appends records to the ``.jsonl`` itself (log lines still reach the
session log), so a run is never lost.

Each record is one JSON object with ``ts`` (UTC ISO-8601), ``kind``, and
``agent_id``. The first record of a launch is ``kind="run"`` and carries
``graph``, ``issue``, ``run_id``, ``order_id``, ``repo_url``, ``title``,
``model``, and ``prompt``. Values that are not JSON are written with ``str``.
Secret values this process can read are replaced with ``[redacted:NAME]``
before the record is published to Redis or appended to the file.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

import redis

from samdesk_contracts.log_session import safe_log_stem
from samdesk_contracts.node_runtime import ENV_NODE
from samdesk_contracts.paths import resolve_logs_root
from samdesk_contracts.secrets import redact, redact_json
from samdesk_contracts.supervisor_client import (
    TRACE_DB,
    redis_url_with_db,
    resolve_redis_url,
)

log = logging.getLogger(__name__)

TRACES_DIRNAME = "Traces"
TRACE_SUFFIX = ".jsonl"
NO_GRAPH = "no-graph"
NO_ISSUE = "no-issue"
LOG_SUFFIX = ".log"

TRACE_STREAM = "AGENTTRACE"
LOG_STREAM = "AGENTLOG"
TRACE_META_PREFIX = "TRACEMETA:"
TRACE_SYNC_GROUP = "engine-trace-sync"
TRACE_STREAM_MAXLEN = 200_000
LOG_STREAM_MAXLEN = 100_000
TRACE_META_TTL_SEC = 7 * 24 * 3600
REDIS_RETRY_SEC = 30.0

_clients: dict[str, Any] = {}
_clients_lock = threading.Lock()


def trace_redis_url(redis_url: Optional[str] = None) -> str:
    """``REDIS_URL`` (or ``redis_url``) pointed at ``TRACE_DB``."""
    return redis_url_with_db(resolve_redis_url(redis_url), TRACE_DB)


def trace_redis(redis_url: Optional[str] = None) -> Any:
    """Shared client on the trace DB, one per URL."""
    url = trace_redis_url(redis_url)
    with _clients_lock:
        client = _clients.get(url)
        if client is None:
            client = redis.Redis.from_url(
                url, decode_responses=True, socket_connect_timeout=2, socket_timeout=5
            )
            _clients[url] = client
        return client


def trace_meta_key(agent_id: str) -> str:
    return f"{TRACE_META_PREFIX}{agent_id}"


def traces_root() -> Path:
    return resolve_logs_root() / TRACES_DIRNAME


def trace_graph_dir(graph: str) -> str:
    text = Path(str(graph or "").strip()).stem
    return safe_log_stem(text) if text else NO_GRAPH


def trace_issue_dir(issue: str) -> str:
    text = str(issue or "").strip().lstrip("#")
    return f"issue-{safe_log_stem(text)}" if text else NO_ISSUE


def trace_path(*, agent_id: str, graph: str = "", issue: str = "") -> Path:
    """``metrics/Traces/<graph>/issue-<n>/<agent_id>.jsonl``."""
    return (
        traces_root()
        / trace_graph_dir(graph)
        / trace_issue_dir(issue)
        / f"{safe_log_stem(agent_id)}{TRACE_SUFFIX}"
    )


def log_path(trace: Path) -> Path:
    """The ``.log`` beside a trace's ``.jsonl``."""
    return Path(trace).with_suffix(LOG_SUFFIX)


def append_line(path: Path, line: str) -> None:
    """Append one line, creating folders. Raises ``OSError``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def find_trace(agent_id: str) -> Optional[Path]:
    """The trace a launch already created for this agent, whatever its graph."""
    name = f"{safe_log_stem(agent_id)}{TRACE_SUFFIX}"
    root = traces_root()
    if not root.is_dir():
        return None
    found = sorted(root.glob(f"*/*/{name}"))
    return found[0] if found else None


def to_plain(value: Any) -> Any:
    """JSON-ready copy of an SDK message: dataclasses and mappings become dicts."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            item.name: to_plain(getattr(value, item.name))
            for item in dataclasses.fields(value)
        }
    if isinstance(value, Mapping):
        return {str(key): to_plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_plain(item) for item in value]
    to_json = getattr(value, "to_json", None)
    if callable(to_json):
        try:
            return to_plain(to_json())
        except Exception:  # noqa: BLE001 — fall back to the repr below
            pass
    return str(value)


class TraceFile:
    """One agent's trace. Records go to Redis; ``path`` is where they are filed.

    A failed write never stops the run: with Redis down a record is appended
    to ``path`` directly and Redis is retried after ``REDIS_RETRY_SEC``.
    """

    def __init__(
        self,
        path: Path,
        agent_id: str,
        *,
        graph: str = "",
        issue: str = "",
        client: Any = None,
    ) -> None:
        self.path = Path(path)
        self.agent_id = str(agent_id or "")
        self.graph = str(graph or "")
        self.issue = str(issue or "")
        self.node = (os.environ.get(ENV_NODE) or "").strip()
        self._client = client
        self._retry_at = 0.0
        self._warned = False
        self._redis_warned = False

    @classmethod
    def open(
        cls, agent_id: str, *, graph: str = "", issue: str = "", client: Any = None
    ) -> "TraceFile":
        """The trace for ``agent_id``. Without ``graph`` / ``issue`` (a
        reattach) they come from ``TRACEMETA``; the file is the existing one,
        else ``trace_path``."""
        found = find_trace(agent_id)
        trace = cls(
            found or trace_path(agent_id=agent_id, graph=graph, issue=issue),
            agent_id,
            graph=graph,
            issue=issue,
            client=client,
        )
        if not (graph or issue):
            meta = trace._redis_call(lambda r: r.hgetall(trace_meta_key(trace.agent_id)))
            trace.graph = str((meta or {}).get("graph") or "")
            trace.issue = str((meta or {}).get("issue") or "")
        if found is None:
            trace.path = trace_path(agent_id=agent_id, graph=trace.graph, issue=trace.issue)
        trace._remember()
        return trace

    def write(self, kind: str, /, **fields: Any) -> None:
        record: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "kind": kind,
            "agent_id": self.agent_id,
        }
        for key, value in fields.items():
            if key not in record:
                record[key] = to_plain(value)
        # Redact the values, then serialize: json.dumps escapes a quote,
        # backslash, or newline inside a secret, and redacting the dumped text
        # would miss it. The final pass still catches anything else.
        line = redact(json.dumps(redact_json(record), ensure_ascii=False, default=str))
        entry = {
            "agent_id": self.agent_id,
            "graph": self.graph,
            "issue": self.issue,
            "record": line,
        }
        if self._xadd(TRACE_STREAM, entry, TRACE_STREAM_MAXLEN):
            return
        try:
            append_line(self.path, line)
        except OSError as exc:
            if not self._warned:
                self._warned = True
                log.warning("Could not write trace %s: %s", self.path, exc)

    def log(self, line: str, *, level: str = "INFO") -> None:
        """One short session line for this agent on ``AGENTLOG``."""
        # Redact before collapsing whitespace: a secret that spans a newline
        # only matches while the newline is still there.
        text = " ".join(redact(str(line or "")).split())
        if not text:
            return
        self._xadd(
            LOG_STREAM,
            {
                "agent_id": self.agent_id,
                "node": self.node,
                "graph": self.graph,
                "issue": self.issue,
                "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "level": str(level or "INFO"),
                "line": text,
            },
            LOG_STREAM_MAXLEN,
        )

    def _remember(self) -> None:
        key = trace_meta_key(self.agent_id)
        mapping = {"graph": self.graph, "issue": self.issue, "node": self.node}

        def _save(client: Any) -> bool:
            client.hset(key, mapping=mapping)
            client.expire(key, TRACE_META_TTL_SEC)
            return True

        self._redis_call(_save)

    def _xadd(self, stream: str, entry: Mapping[str, str], maxlen: int) -> bool:
        return bool(
            self._redis_call(
                lambda r: r.xadd(stream, dict(entry), maxlen=maxlen, approximate=True)
            )
        )

    def _redis_call(self, call: Any) -> Any:
        """``call(client)``, or None while Redis is down or backing off."""
        now = time.monotonic()
        if now < self._retry_at:
            return None
        try:
            return call(self._client if self._client is not None else trace_redis())
        except Exception as exc:  # noqa: BLE001 — Redis down falls back to the file
            self._retry_at = now + REDIS_RETRY_SEC
            if not self._redis_warned:
                self._redis_warned = True
                log.warning(
                    "Trace Redis unavailable for %s, writing %s: %s",
                    self.agent_id,
                    self.path,
                    exc,
                )
            return None
