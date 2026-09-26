"""Agent-run traces: one JSONL file per cloud agent, beside the session logs.

Session logs are for operating MegaDesk and keep one short line per event. A
trace is the whole record of one agent run: the prompt, every assistant block,
whole thinking blocks, and tool calls with their arguments and results. Layout::

    Logs/
      Traces/
        <graph>/              # stem of the graph file that dispatched the order
          issue-<n>/          # or no-issue/
            <agent_id>.jsonl

``<graph>`` is ``no-graph`` when the order did not say. Traces sit outside the
timestamp session folders, so a backend that restarts during a run appends to
the file its launch created; ``find_trace`` locates it by agent id.

Each line is one JSON object with ``ts`` (UTC ISO-8601), ``kind``, and
``agent_id``. The first line of a launch is ``kind="run"`` and carries
``graph``, ``issue``, ``run_id``, ``order_id``, ``repo_url``, ``title``,
``model``, and ``prompt``. Values that are not JSON are written with ``str``.
Secret values this process can read are written as ``[redacted:NAME]``.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional

from megadesk_contracts.log_session import safe_log_stem
from megadesk_contracts.paths import resolve_logs_root
from megadesk_contracts.secrets import redact

log = logging.getLogger(__name__)

TRACES_DIRNAME = "Traces"
TRACE_SUFFIX = ".jsonl"
NO_GRAPH = "no-graph"
NO_ISSUE = "no-issue"


def traces_root() -> Path:
    return resolve_logs_root() / TRACES_DIRNAME


def trace_graph_dir(graph: str) -> str:
    text = Path(str(graph or "").strip()).stem
    return safe_log_stem(text) if text else NO_GRAPH


def trace_issue_dir(issue: str) -> str:
    text = str(issue or "").strip().lstrip("#")
    return f"issue-{safe_log_stem(text)}" if text else NO_ISSUE


def trace_path(*, agent_id: str, graph: str = "", issue: str = "") -> Path:
    """``Logs/Traces/<graph>/issue-<n>/<agent_id>.jsonl``."""
    return (
        traces_root()
        / trace_graph_dir(graph)
        / trace_issue_dir(issue)
        / f"{safe_log_stem(agent_id)}{TRACE_SUFFIX}"
    )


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
    """Append-only JSONL for one agent. A failed write never stops the run."""

    def __init__(self, path: Path, agent_id: str) -> None:
        self.path = Path(path)
        self.agent_id = str(agent_id or "")
        self._warned = False

    @classmethod
    def open(cls, agent_id: str, *, graph: str = "", issue: str = "") -> "TraceFile":
        """The existing trace for ``agent_id``, else a new one at ``trace_path``."""
        path = find_trace(agent_id) or trace_path(
            agent_id=agent_id, graph=graph, issue=issue
        )
        return cls(path, agent_id)

    def write(self, kind: str, /, **fields: Any) -> None:
        record: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "kind": kind,
            "agent_id": self.agent_id,
        }
        for key, value in fields.items():
            if key not in record:
                record[key] = to_plain(value)
        line = redact(json.dumps(record, ensure_ascii=False, default=str))
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError as exc:
            if not self._warned:
                self._warned = True
                log.warning("Could not write trace %s: %s", self.path, exc)
