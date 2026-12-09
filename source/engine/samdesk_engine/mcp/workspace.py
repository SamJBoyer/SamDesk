"""The MCP server's hands on SamDesk: the graph runners, by graph name.

Every graph-scoped method takes the runner's graph name (the file stem in the
graphs home). Reads come from ``RUNNER:STATE:<graph>`` and
``RUNNER:MEMBER:<graph>:<id>``; edits and actions are runner-protocol requests
whose replies are waited for (``samdesk_engine.mcp.runners``). All of it runs
on the calling MCP worker thread and never touches the frame.

The frame is used twice: the node catalog is built once on it (front-end specs
are discovered there), and ``screenshot`` reads the canvas, the one tool that
needs it. The Engine never imports the canvas, so the board is reached as
``engine.panel("canvas").board``.
"""

from __future__ import annotations

import json
import shutil
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from samdesk_contracts.actions import ActionError, find_action
from samdesk_contracts.chrome import canonical_node_name, costume_for
from samdesk_contracts.discovery import iter_node_manifests
from samdesk_contracts.runner import protocol as rp
from samdesk_ui import capture
from samdesk_ui.cables import kinds_compatible

from samdesk_engine.mcp import arrange as layout_math
from samdesk_engine.mcp import describe as describe_math
from samdesk_engine.mcp.errors import ToolError
from samdesk_engine.mcp.runners import RunnerClient

FRAME_TIMEOUT = 10.0
# Discovering the front-end specs imports every node.
SLOW_FRAME_TIMEOUT = 60.0
BACKUP_DIR = ".mcp-backup"
GRAPH_SUFFIX = ".json"
MEMBER_WAIT_SEC = 3.0
LIST_ROWS = 50
STATE_TEXT_CHARS = 4000
# World-size guess for a node whose record carries no size (chrome around the body).
CHROME_SIZE = (24.0, 64.0)
# The state keys a status line may come from, first present wins.
STATUS_KEYS = ("status", "fault", "note")
_LAMP_OF_TONE = {
    "success": "success",
    "failure": "failure",
    "pending": "pending",
    "warning": "warning",
    "muted": "off",
}
_LAMP_OF_CONN = {
    "connected": "success",
    "connecting": "pending",
    "error": "failure",
    "off": "off",
    "down": "failure",
}
# Machine words a node publishes as its status when it publishes no tone.
_TONE_OF_WORD = {"reachable": "success", "unreachable": "failure", "checking": "pending"}
_ROW_TEXT_KEYS = ("label", "title", "name", "text", "id", "order_id")

__all__ = ["ToolError", "Workspace"]


def _plain(value: Any, depth: int = 0) -> Any:
    """``value`` as JSON-ready data."""
    if depth > 8:
        return str(value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        return {str(k): _plain(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_plain(v, depth + 1) for v in value]
    return str(value)


def _bound(value: Any, flags: list[bool]) -> Any:
    """``value`` with long lists and strings cut; ``flags`` gets True when anything was."""
    if isinstance(value, str):
        if len(value) > STATE_TEXT_CHARS:
            flags.append(True)
            return value[:STATE_TEXT_CHARS] + "… [cut]"
        return value
    if isinstance(value, Mapping):
        return {str(k): _bound(v, flags) for k, v in value.items()}
    if isinstance(value, list):
        if len(value) > 100:
            flags.append(True)
            value = value[:100]
        return [_bound(v, flags) for v in value]
    return value


def _records(document: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """The members of a graph document, by member id."""
    members = document.get("members") or {}
    if isinstance(members, list):
        members = {str(r.get("member_id")): r for r in members if isinstance(r, Mapping)}
    return {str(k): dict(v) for k, v in members.items() if isinstance(v, Mapping)}


def _same_value(requested: str, effective: str) -> bool:
    """Equal as text, or as numbers ('300' and '300.0' are the same ask)."""
    if requested == effective:
        return True
    try:
        return float(requested) == float(effective)
    except (TypeError, ValueError):
        return False


def _adjusted(requested: Mapping[str, str], effective: Mapping[str, str]) -> dict[str, dict[str, str]]:
    """The requested parameters whose effective value differs: the node changed them."""
    return {
        name: {"requested": str(value), "effective": str(effective.get(name, ""))}
        for name, value in requested.items()
        if not _same_value(str(value), str(effective.get(name, "")))
    }


def _nickname(record: Mapping[str, Any], node: str) -> str:
    saved = " ".join(str(record.get("nickname") or "").split())
    if not saved or canonical_node_name(saved) == node:
        return node
    return saved


def status_line(state: Mapping[str, Any]) -> tuple[str, str]:
    """``(text, tone)`` of the status line a model's ``state()`` publishes.

    Boards and the Gh node publish ``status`` (boards add ``tone``); a node
    with no status text but a ``fault`` or ``note`` shows that instead, a
    fault in the failure tone.
    """
    for key in STATUS_KEYS:
        text = state.get(key)
        if isinstance(text, str) and text.strip():
            tone = state.get("tone")
            if not isinstance(tone, str) or not tone:
                tone = "failure" if key == "fault" else _TONE_OF_WORD.get(text.strip().lower(), "muted")
            return text.strip(), tone
    return "", "muted"


def state_lamps(state: Mapping[str, Any]) -> list[dict[str, str]]:
    """The lamps a state implies: its status tone and its connection phase."""
    lamps: list[dict[str, str]] = []
    text, tone = status_line(state)
    if text:
        lamps.append({"name": "status", "state": _LAMP_OF_TONE.get(tone, "off")})
    conn = state.get("conn")
    if isinstance(conn, str) and conn:
        lamps.append({"name": "connection", "state": _LAMP_OF_CONN.get(conn, "off")})
    return lamps


def state_lists(state: Mapping[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    """Every list of records in a state, as ``{name, rows: [{text, id?}]}``."""
    out: list[dict[str, Any]] = []
    cut = False
    for name, value in state.items():
        if not isinstance(value, list) or not value or not all(isinstance(r, Mapping) for r in value):
            continue
        rows = []
        for row in value[:LIST_ROWS]:
            text = next((str(row[k]) for k in _ROW_TEXT_KEYS if row.get(k) not in (None, "")), "")
            item: dict[str, Any] = {"text": text}
            ident = row.get("id") or row.get("key") or row.get("order_id")
            if ident not in (None, ""):
                item["id"] = str(ident)
            lamps = row.get("lamps")
            if isinstance(lamps, list):
                item["lamps"] = lamps
            rows.append(item)
        cut = cut or len(value) > LIST_ROWS
        out.append({"name": str(name), "rows": rows})
    return out, cut


class Workspace:
    def __init__(self, engine: Any, runners: Optional[RunnerClient] = None) -> None:
        self.engine = engine
        self.runners = runners or RunnerClient()
        self._catalog: Optional[dict[str, dict[str, Any]]] = None
        self._specs: dict[str, Any] = {}
        self._backed_up: set[str] = set()
        self._lock = threading.Lock()

    # --- plumbing ---

    def frame(self, fn: Callable, *args, timeout: float = FRAME_TIMEOUT):
        try:
            return self.engine.call_on_frame(fn, *args, timeout=timeout)
        except TimeoutError as exc:
            raise ToolError(
                f"The canvas did not answer in time ({exc}). It may be busy or shutting down; try again."
            ) from exc

    def _board(self) -> Any:
        panel = self.engine.panel("canvas")
        board = getattr(panel, "board", None)
        if board is None:
            raise ToolError("This Engine hosts no canvas board, so there is nothing to screenshot.")
        return board

    def wait_frames(self, count: int = 2, timeout: float = 5.0) -> None:
        """Let the frame loop render ``count`` more frames."""
        target = int(self.engine.frames) + int(count)
        deadline = time.monotonic() + timeout
        while int(self.engine.frames) < target and time.monotonic() < deadline:
            time.sleep(0.005)

    def graphs_home(self) -> Path:
        """Where graph files live: the Supervisor's graphs directory, else the configured home."""
        supervisor = getattr(self.engine, "supervisor", None)
        configured = getattr(supervisor, "graphs_dir", None)
        if configured:
            return Path(configured)
        from samdesk_engine.supervisor.running_set import default_graphs_dir

        return default_graphs_dir()

    # --- catalog ---

    def catalog(self) -> dict[str, dict[str, Any]]:
        """Every installable node, keyed by name. Built once, on the frame thread."""
        with self._lock:
            if self._catalog is not None:
                return self._catalog
        docs = {name: directory for name, _module, directory in iter_node_manifests()}

        def build() -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
            from samdesk_contracts import discover_frontends

            specs = discover_frontends()
            entries: dict[str, dict[str, Any]] = {}
            for name in sorted(specs):
                spec = specs[name]
                costume = costume_for(name)
                entries[name] = {
                    "name": name,
                    "title": " ".join(str(costume.title).split()),
                    "summary": spec.summary or spec.description,
                    "kind": spec.kind,
                    "has_backend": bool(spec.backends),
                    "pins": [pin.describe() for pin in spec.pins],
                    "parameters": [{"name": p, "description": ""} for p in spec.parameters],
                    "actions": [action.describe() for action in spec.actions],
                }
            return entries, specs

        entries, specs = self.frame(build, timeout=SLOW_FRAME_TIMEOUT)
        for name, entry in entries.items():
            notes = _parameter_notes(docs.get(name))
            for parameter in entry["parameters"]:
                parameter["description"] = notes.get(parameter["name"], "")
        with self._lock:
            self._catalog, self._specs = entries, specs
        return entries

    def node_doc(self, name: str, filename: str) -> str:
        """A node's ``API.md`` or ``README.md``."""
        wanted = canonical_node_name(name)
        for entry, _module, directory in iter_node_manifests():
            if entry == wanted:
                path = directory / filename
                if path.is_file():
                    return path.read_text(encoding="utf-8", errors="replace")
                raise ToolError(f"{wanted} has no {filename}.")
        raise ToolError(f"Unknown node {name!r}. Installed nodes: {', '.join(sorted(self.catalog()))}.")

    def _entry(self, name: str) -> dict[str, Any]:
        catalog = self.catalog()
        entry = catalog.get(canonical_node_name(name))
        if entry is None:
            raise ToolError(
                f"Unknown node {name!r}. Installed nodes: {', '.join(sorted(catalog))}. "
                "Call list_catalog for what each one does."
            )
        return entry

    def _backends_of(self, node: str) -> list[str]:
        spec = self._specs.get(node)
        return [str(ep) for ep in (getattr(spec, "backends", None) or ()) if ep]

    def _size_of(self, record: Mapping[str, Any], node: str) -> tuple[float, float]:
        data = record.get("data") if isinstance(record.get("data"), Mapping) else {}
        try:
            width, height = float(data["width"]), float(data["height"])
            if width > 0 and height > 0:
                return round(width, 1), round(height, 1)
        except (KeyError, TypeError, ValueError):
            pass
        spec = self._specs.get(node)
        return (
            float(getattr(spec, "default_width", 320)) + CHROME_SIZE[0],
            float(getattr(spec, "default_height", 120)) + CHROME_SIZE[1],
        )

    # --- graph snapshot (RUNNER:STATE and RUNNER:MEMBER) ---

    def _running(self, graph: Any) -> str:
        """The graph name when its runner runs; else a refusal listing the running graphs."""
        return self.runners.require_running(graph)

    def _quoted(self, record: Mapping[str, Any], member_id: str) -> str:
        node = canonical_node_name(str(record.get("node_name") or ""))
        return describe_math.quoted({"node": node, "nickname": _nickname(record, node), "member_id": member_id})

    def _record(self, graph: str, state: rp.GraphSnapshot, member_id: str) -> dict[str, Any]:
        records = _records(state.document)
        record = records.get(str(member_id))
        if record is None:
            known = "; ".join(f"{mid} = {self._quoted(r, mid)}" for mid, r in list(records.items())[:30])
            raise ToolError(
                f"No member with id {member_id!r} in graph {graph!r}. "
                + (f"Members: {known}." if known else "The graph is empty; call add_node first.")
            )
        return record

    def graph(self, graph: str) -> dict[str, Any]:
        """The graph as its runner publishes it: members with live state, and cables."""
        name = self._running(graph)
        catalog = self.catalog()
        state = self.runners.state(name)
        records = _records(state.document)
        snapshots = self.runners.members(name, list(records))
        uids = sorted({uid for s in snapshots.values() for uid in s.backends.values()})
        alive = self.runners.backends_alive(uids)
        members = []
        not_installed: list[str] = []
        for member_id, record in records.items():
            node = canonical_node_name(str(record.get("node_name") or ""))
            entry = catalog.get(node)
            if entry is None:
                not_installed.append(str(record.get("node_name") or "?"))
            snap = snapshots.get(member_id)
            text, tone = status_line(snap.state) if snap else ("", "muted")
            position = record.get("position") or [0.0, 0.0]
            declared = {(p["name"], p["role"]): p for p in (entry or {}).get("pins", [])}
            width, height = self._size_of(record, node)
            members.append(
                {
                    "member_id": member_id,
                    "node": node,
                    "nickname": _nickname(record, node),
                    "position": [float(position[0]), float(position[1])],
                    "size": [width, height],
                    "parameters": dict(snap.parameters if snap else (record.get("parameters") or {})),
                    "status": text,
                    "tone": tone,
                    "error": snap.error if snap else "",
                    "model": snap.status if snap else "pending",
                    "backend": self._backend_state(self._backends_of(node), snap, alive),
                    "pins": [
                        {"name": p["name"], "kind": p["kind"], "role": p["role"], "required": bool(p.get("required"))}
                        for p in declared.values()
                    ],
                    "summary": (entry or {}).get("summary", ""),
                }
            )
        cables = [
            {
                "src": {"member": c["src"]["member_id"], "pin": c["src"]["name"]},
                "dst": {"member": c["dst"]["member_id"], "pin": c["dst"]["name"]},
                "kind": c["kind"],
            }
            for c in state.document.get("connections") or []
            if isinstance(c, Mapping)
        ]
        return {
            "graph": name,
            "path": state.path,
            "name": name,
            "status": state.status,
            "rev": state.rev,
            "members": members,
            "cables": cables,
            "not_installed": sorted(set(not_installed)),
        }

    def describe(self, graph: str) -> dict[str, Any]:
        described = describe_math.describe(self.graph(graph))
        return {**described, "graph": str(graph)}

    @staticmethod
    def _backend_state(
        endpoints: list[str], snap: Optional[rp.MemberSnapshot], alive: Optional[Mapping[str, bool]]
    ) -> dict[str, Any]:
        if not endpoints:
            return {"state": "none", "endpoints": []}
        if alive is None:
            return {"state": "unknown", "endpoints": endpoints, "detail": "Redis unreachable"}
        have = snap.backends if snap else {}
        up = [ep for ep in endpoints if have.get(ep) and alive.get(have[ep])]
        return {"state": "running" if len(up) == len(endpoints) else "not running", "endpoints": endpoints}

    def read_node(self, graph: str, member_id: str) -> dict[str, Any]:
        """What the member's model publishes now: status line, lamps, lists, state, parameters."""
        name = self._running(graph)
        state = self.runners.state(name)
        record = self._record(name, state, member_id)
        node = canonical_node_name(str(record.get("node_name") or ""))
        snap = self.runners.member(name, member_id)
        alive = None
        if snap is not None:
            alive = self.runners.backends_alive(sorted(set(snap.backends.values())))
        published = dict(snap.state) if snap else {}
        text, tone = status_line(published)
        lists, list_cut = state_lists(published)
        flags: list[bool] = []
        bounded = _bound(_plain(published), flags)
        return {
            "graph": name,
            "member_id": member_id,
            "node": node,
            "nickname": _nickname(record, node),
            "member_status": snap.status if snap else "pending",
            "status": {"text": text, "tone": tone},
            "lamps": state_lamps(published),
            "lists": lists,
            "state": bounded,
            "outputs": _bound(_plain(snap.outputs), flags) if snap else {},
            "parameters": dict(snap.parameters if snap else (record.get("parameters") or {})),
            "backend": self._backend_state(self._backends_of(node), snap, alive),
            "last_error": snap.error if snap else "",
            "truncated": bool(flags) or list_cut,
        }

    def _await_member(self, graph: str, member_id: str) -> Optional[rp.MemberSnapshot]:
        """A new member's first snapshot (written just after its ``design`` event)."""
        deadline = time.monotonic() + MEMBER_WAIT_SEC
        while True:
            snap = self.runners.member(graph, member_id)
            if snap is not None or time.monotonic() >= deadline:
                return snap
            time.sleep(0.05)

    # --- supervisor status ---

    @staticmethod
    def _runners_from_redis(client: Any, now: datetime) -> list[dict[str, Any]]:
        """Runners as Redis shows them (``RUNNER:GRAPHS`` and each
        ``RUNNER:HB:<graph>``), for an Engine whose Supervisor is not the one
        running them. No uptime or back-ends: only the owner knows those."""
        rows: list[dict[str, Any]] = []
        for graph in sorted(client.smembers(rp.GRAPHS_KEY) or ()):
            beat = client.hgetall(rp.heartbeat_key(graph)) or {}
            age = None
            try:
                at = datetime.fromisoformat(str(beat.get("beat_at") or ""))
                if at.tzinfo is None:
                    at = at.replace(tzinfo=timezone.utc)
                age = max(0.0, round((now - at).total_seconds(), 1))
            except ValueError:
                pass
            pid = str(beat.get("pid") or "")
            rows.append(
                {
                    "graph": graph,
                    "in_running_set": True,
                    "status": str(beat.get("status") or "not responding"),
                    "runner_id": str(beat.get("runner_id") or ""),
                    "pid": int(pid) if pid.isdigit() else None,
                    "alive": bool(beat),
                    "uptime_seconds": None,
                    "heartbeat_age_seconds": age,
                    "backends": [],
                }
            )
        return rows

    def supervisor_status(self) -> dict[str, Any]:
        from samdesk_contracts.parameters import coerce_parameters

        supervisor = getattr(self.engine, "supervisor", None)
        status: dict[str, Any] = {
            "supervisor": {
                "state": str(getattr(supervisor, "state", "") or "not started"),
                "owner": str(getattr(supervisor, "owner", "") or ""),
                "holder": str(getattr(supervisor, "holder", "") or ""),
            },
            "redis": "unreachable",
            "lock": {"holder": "", "ttl_seconds": None, "alive": False},
            "backends": [],
            "runners": [],
        }
        # Graph runners: the in-process Supervisor knows pids, uptimes and
        # member back-ends; a standby Engine falls back to Redis below.
        runner_status = getattr(supervisor, "runner_status", None)
        if callable(runner_status):
            try:
                status["runners"] = list(runner_status())
            except Exception as exc:  # noqa: BLE001 - a status read never fails the tool
                status["runners_error"] = f"{type(exc).__name__}: {exc}"
        try:
            from samdesk_contracts import SupervisorClient
            from samdesk_contracts.node_runtime import heartbeat_key

            client = SupervisorClient()
            if not client.redis_ok():
                return status
            status["redis"] = "ok"
            holder = client.redis.get("SUPERVISOR:SINGLETON")
            ttl = client.redis.ttl("SUPERVISOR:SINGLETON")
            status["lock"] = {
                "holder": str(holder or ""),
                "ttl_seconds": int(ttl) if isinstance(ttl, int) and ttl >= 0 else None,
                "alive": bool(client.backend_ok()),
            }
            now = datetime.now(timezone.utc)
            for entry in client.list_running():
                uid = str(entry.get("unique_id") or "")
                try:
                    member = str(coerce_parameters(entry.get("parameters")).get("MEMBER_ID") or "")
                except Exception:
                    member = ""
                uptime = None
                try:
                    started = datetime.fromisoformat(str(entry.get("launched_at") or ""))
                    if started.tzinfo is None:
                        started = started.replace(tzinfo=timezone.utc)
                    uptime = max(0, int((now - started).total_seconds()))
                except ValueError:
                    pass
                pid = entry.get("node_pid") or entry.get("PID") or ""
                status["backends"].append(
                    {
                        "endpoint": str(entry.get("node_endpoint") or ""),
                        "member_id": member,
                        "unique_id": uid,
                        "pid": int(pid) if str(pid).isdigit() else None,
                        "alive": bool(uid and client.redis.exists(heartbeat_key(uid))),
                        "status": str(entry.get("status") or ""),
                        "uptime_seconds": uptime,
                    }
                )
            if not status["runners"]:
                status["runners"] = self._runners_from_redis(client.redis, now)
        except Exception as exc:  # noqa: BLE001 - a status read never fails the tool
            status["redis"] = f"error: {type(exc).__name__}"
        return status

    # --- design: members ---

    def _design(self, graph: str, builder: Callable[..., rp.Request], what: str, *args: Any, **kw: Any) -> dict[str, Any]:
        """One design command; the reply's ``rev`` and ``changed``."""
        return self.runners.design(self.runners.build(builder, graph, *args, **kw), what)

    def add_node(
        self,
        graph: str,
        node: str,
        nickname: str,
        position: Optional[list[float]] = None,
        parameters: Optional[Mapping[str, Any]] = None,
    ) -> dict[str, Any]:
        entry = self._entry(node)
        label = " ".join(str(nickname or "").split())
        if not label:
            raise ToolError("nickname is required: label the node for the person watching, e.g. 'Bug intake'.")
        values = self._check_parameters(entry, parameters)
        name = self._running(graph)
        state = self.runners.state(name)
        where = position if position is not None else self._auto_place(entry, state)
        member_id = str(uuid.uuid4())
        record: dict[str, Any] = {
            "member_id": member_id,
            "node_name": entry["name"],
            "nickname": label,
            "position": [float(where[0]), float(where[1])],
        }
        if values:
            record["parameters"] = values
        result = self._design(name, rp.design_add_member, f"adding {entry['name']}", record)
        snap = self._await_member(name, member_id)
        effective = self._effective_parameters(name, member_id, int(result.get("rev") or 0))
        return {
            "graph": name,
            "member_id": member_id,
            "node": entry["name"],
            "nickname": label,
            "position": [float(where[0]), float(where[1])],
            "member_status": snap.status if snap else "pending",
            "error": snap.error if snap else "",
            "parameters": effective,
            "adjusted": _adjusted(values, effective),
            "rev": result.get("rev"),
        }

    def _effective_parameters(self, graph: str, member_id: str, rev: int) -> dict[str, str]:
        """The member's parameters as the runner published them after the design
        command: what the model kept, which may differ from what was asked."""
        state = self.runners.state(graph, at_least=rev)
        return {str(k): str(v) for k, v in (self._record(graph, state, member_id).get("parameters") or {}).items()}

    def _layout_members(self, state: rp.GraphSnapshot) -> list[dict[str, Any]]:
        catalog = self.catalog()
        out = []
        for member_id, record in _records(state.document).items():
            node = canonical_node_name(str(record.get("node_name") or ""))
            position = record.get("position") or [0.0, 0.0]
            width, height = self._size_of(record, node)
            out.append(
                {
                    "member_id": member_id,
                    "x": float(position[0]),
                    "y": float(position[1]),
                    "width": width,
                    "height": height,
                    "pins": (catalog.get(node) or {}).get("pins", []),
                }
            )
        return out

    def _auto_place(self, entry: Mapping[str, Any], state: rp.GraphSnapshot) -> tuple[float, float]:
        """Right of a member that can feed this node, left of one it can feed,
        else the first free grid slot. Never on top of another node."""
        spec = self._specs.get(entry["name"])
        size = (
            float(getattr(spec, "default_width", 320)) + CHROME_SIZE[0],
            float(getattr(spec, "default_height", 120)) + CHROME_SIZE[1],
        )
        taken = []
        feeders: list[tuple[float, float, float]] = []
        fed: list[tuple[float, float, float]] = []
        wants = {p["kind"] for p in entry["pins"] if p["role"] == "in"}
        gives = {p["kind"] for p in entry["pins"] if p["role"] == "out"}
        for member in self._layout_members(state):
            x, y, width, height = member["x"], member["y"], member["width"], member["height"]
            taken.append((x, y, x + width, y + height))
            if wants & {p["kind"] for p in member["pins"] if p["role"] == "out"}:
                feeders.append((x + width, y, x))
            if gives & {p["kind"] for p in member["pins"] if p["role"] == "in"}:
                fed.append((x, y, x))
        if feeders:
            right, y, _x = max(feeders)
            start = (right + layout_math.COLUMN_GAP, y)
        elif fed:
            left, y, _x = min(fed)
            start = (max(layout_math.ORIGIN[0], left - size[0] - layout_math.COLUMN_GAP), y)
        else:
            start = layout_math.ORIGIN
        return layout_math.free_slot(size, taken, start)

    @staticmethod
    def _check_parameters(entry: Mapping[str, Any], parameters: Optional[Mapping[str, Any]]) -> dict[str, str]:
        names = [p["name"] for p in entry["parameters"]]
        values: dict[str, str] = {}
        for name, value in (parameters or {}).items():
            if name not in names:
                raise ToolError(
                    f"{entry['name']} has no parameter {name!r}. "
                    + (f"Its parameters: {', '.join(names)}." if names else "It takes no parameters.")
                )
            if isinstance(value, bool):
                value = "1" if value else "0"
            values[str(name)] = value if isinstance(value, str) else json.dumps(value) if isinstance(value, (list, dict)) else str(value)
        return values

    def remove_node(self, graph: str, member_id: str) -> dict[str, Any]:
        name = self._running(graph)
        state = self.runners.state(name)
        record = self._record(name, state, member_id)
        node = canonical_node_name(str(record.get("node_name") or ""))
        brief = {"graph": name, "member_id": member_id, "node": node, "nickname": _nickname(record, node)}
        result = self._design(name, rp.design_remove_member, f"removing {member_id}", member_id)
        return {**brief, "rev": result.get("rev")}

    def rename_node(self, graph: str, member_id: str, nickname: str) -> dict[str, Any]:
        label = " ".join(str(nickname or "").split())
        if not label:
            raise ToolError("nickname must not be blank.")
        name = self._running(graph)
        state = self.runners.state(name)
        record = self._record(name, state, member_id)
        node = canonical_node_name(str(record.get("node_name") or ""))
        previous = _nickname(record, node)
        result = self._design(name, rp.design_rename, f"renaming {member_id}", member_id, label)
        return {
            "graph": name,
            "member_id": member_id,
            "node": node,
            "nickname": label,
            "previous": previous,
            "rev": result.get("rev"),
        }

    def set_parameters(self, graph: str, member_id: str, parameters: Mapping[str, Any]) -> dict[str, Any]:
        name = self._running(graph)
        state = self.runners.state(name)
        record = self._record(name, state, member_id)
        node = canonical_node_name(str(record.get("node_name") or ""))
        values = self._check_parameters(self._entry(node), parameters)
        if not values:
            raise ToolError("parameters is empty; pass at least one {name: value}.")
        before = dict(record.get("parameters") or {})
        result = self._design(name, rp.design_set_parameters, f"setting parameters on {member_id}", member_id, values)
        after = self._effective_parameters(name, member_id, int(result.get("rev") or 0))
        return {
            "graph": name,
            "member_id": member_id,
            "node": node,
            "nickname": _nickname(record, node),
            "parameters": after,
            "adjusted": _adjusted(values, after),
            "changed": sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k)),
            "rev": result.get("rev"),
        }

    # --- design: cables ---

    def _pin(self, graph: str, state: rp.GraphSnapshot, member_id: str, pin: str, role: str) -> tuple[dict, dict]:
        record = self._record(graph, state, member_id)
        node = canonical_node_name(str(record.get("node_name") or ""))
        pins = (self._entry(node)["pins"]) if node in self.catalog() else []
        member = {
            "member_id": member_id,
            "node": node,
            "nickname": _nickname(record, node),
            "pins": pins,
        }
        wanted = str(pin or "").strip()
        for candidate in pins:
            if candidate["name"] == wanted and candidate["role"] == role:
                return member, candidate
        side = "output" if role == "out" else "input"
        options = [f"{p['name']} ({p['kind']})" for p in pins if p["role"] == role]
        other = [p["name"] for p in pins if p["role"] != role and p["name"] == wanted]
        hint = (
            f" '{wanted}' is an {'input' if role == 'out' else 'output'} there; "
            "src must be an output and dst an input."
            if other
            else ""
        )
        raise ToolError(
            f"{describe_math.quoted(member)} has no {side} pin {wanted!r}.{hint} "
            + (f"Its {side} pins: {', '.join(options)}." if options else f"It has no {side} pins.")
        )

    @staticmethod
    def _connection(src_id: str, src_pin: str, dst_id: str, dst_pin: str, kind: str) -> dict[str, Any]:
        return {
            "src": {"member_id": src_id, "name": src_pin, "role": "out"},
            "dst": {"member_id": dst_id, "name": dst_pin, "role": "in"},
            "kind": kind,
        }

    def connect(self, graph: str, src_member_id: str, src_pin: str, dst_member_id: str, dst_pin: str) -> dict[str, Any]:
        name = self._running(graph)
        state = self.runners.state(name)
        src_member, src = self._pin(name, state, src_member_id, src_pin, "out")
        dst_member, dst = self._pin(name, state, dst_member_id, dst_pin, "in")
        if not kinds_compatible({"kind": src["kind"]}, {"kind": dst["kind"]}):
            fits = [p["name"] for p in dst_member["pins"] if p["role"] == "in" and p["kind"] == src["kind"]]
            raise ToolError(
                f"blocked — {src['kind']} cannot feed a {dst['kind']} pin. "
                + (
                    f"On {describe_math.quoted(dst_member)}, {src['kind']} fits: {', '.join(fits)}."
                    if fits
                    else f"{describe_math.quoted(dst_member)} has no {src['kind']} input."
                )
            )
        connection = self._connection(src_member_id, src["name"], dst_member_id, dst["name"], src["kind"])
        result = self._design(name, rp.design_connect, "connecting the pins", connection)
        return {
            "graph": name,
            "src": {"member": src_member_id, "pin": src["name"]},
            "dst": {"member": dst_member_id, "pin": dst["name"]},
            "kind": src["kind"],
            "note": "" if result.get("changed") else "already cabled; nothing changed",
            "rev": result.get("rev"),
            "labels": [describe_math.quoted(src_member), describe_math.quoted(dst_member)],
        }

    def disconnect(
        self, graph: str, src_member_id: str, src_pin: str, dst_member_id: str, dst_pin: str
    ) -> dict[str, Any]:
        name = self._running(graph)
        state = self.runners.state(name)
        src_member, src = self._pin(name, state, src_member_id, src_pin, "out")
        dst_member, dst = self._pin(name, state, dst_member_id, dst_pin, "in")
        connection = self._connection(src_member_id, src["name"], dst_member_id, dst["name"], src["kind"])
        result = self._design(name, rp.design_disconnect, "cutting the cable", connection)
        if not result.get("changed"):
            raise ToolError(
                f"There is no cable from {describe_math.quoted(src_member)}.{src['name']} to "
                f"{describe_math.quoted(dst_member)}.{dst['name']}. Call get_graph for the cables."
            )
        return {
            "graph": name,
            "src": {"member": src_member_id, "pin": src["name"]},
            "dst": {"member": dst_member_id, "pin": dst["name"]},
            "kind": src["kind"],
            "rev": result.get("rev"),
            "labels": [describe_math.quoted(src_member), describe_math.quoted(dst_member)],
        }

    # --- actions ---

    def _brief(self, graph: str, member_id: str) -> dict[str, Any]:
        name = self._running(graph)
        state = self.runners.state(name)
        record = self._record(name, state, member_id)
        node = canonical_node_name(str(record.get("node_name") or ""))
        return {"graph": name, "member_id": member_id, "node": node, "nickname": _nickname(record, node)}

    def actions(self, graph: str, member_id: str) -> dict[str, Any]:
        brief = self._brief(graph, member_id)
        entry = self._entry(brief["node"])
        return {**brief, "actions": entry["actions"]}

    def find_action(self, graph: str, member_id: str, action: str) -> tuple[dict[str, Any], Any]:
        brief = self._brief(graph, member_id)
        self._entry(brief["node"])
        spec = self._specs.get(brief["node"])
        actions = tuple(getattr(spec, "actions", ()) or ())
        found = find_action(actions, action)
        if found is None:
            names = ", ".join(a.name for a in actions)
            raise ToolError(
                f"{brief['node']} has no action {action!r}. "
                + (f"Its actions: {names}." if names else "It has no actions; its face is its interface.")
            )
        return brief, found

    def call_action(self, brief: Mapping[str, Any], action: Any, args: Optional[Mapping[str, Any]]) -> Any:
        """Check ``args`` against the catalog, then ask the runner; its return value comes back."""
        try:
            kwargs = action.check_args(args)
        except ActionError as exc:
            raise ToolError(str(exc)) from exc
        return _plain(self.runners.action(brief["graph"], brief["member_id"], action.name, kwargs or None))

    # --- layout ---

    def arrange(self, graph: str) -> dict[str, Any]:
        graph_payload = self.graph(graph)
        name = graph_payload["graph"]
        members = graph_payload["members"]
        sizes = {m["member_id"]: (m["size"][0], m["size"][1]) for m in members}
        current = {m["member_id"]: (m["position"][0], m["position"][1]) for m in members}
        edges = [(c["src"]["member"], c["dst"]["member"]) for c in graph_payload["cables"]]
        placed = layout_math.arrange(sizes, edges, current)
        rev = graph_payload["rev"]
        for member in members:
            mid = member["member_id"]
            target = placed[mid]
            if abs(target[0] - current[mid][0]) <= 0.5 and abs(target[1] - current[mid][1]) <= 0.5:
                continue
            result = self._design(name, rp.design_place, f"placing {mid}", mid, [target[0], target[1]])
            rev = max(rev, int(result.get("rev") or 0))
        return {
            "graph": name,
            "rev": rev,
            "positions": [
                {
                    "member_id": m["member_id"],
                    "nickname": m["nickname"],
                    "position": [placed[m["member_id"]][0], placed[m["member_id"]][1]],
                }
                for m in members
            ],
        }

    # --- screenshot (the one tool that needs the canvas) ---

    def screenshot(self, graph: str, target: str, member_id: Optional[str]) -> tuple[bytes, dict[str, Any]]:
        name = self.runners.check_graph(graph)
        viewing = str(self.frame(lambda: getattr(self._board().viewer, "graph", "") or ""))
        if viewing != name:
            raise ToolError(
                (f"The canvas is showing graph {viewing!r}, not {name!r}. " if viewing else
                 f"The canvas is showing no graph, not {name!r}. ")
                + "screenshot captures only what is on screen, and this server does not switch the "
                "canvas view: ask the person to view it (Supervisor > graphs > view), or "
                "read the graph with get_graph / describe_graph instead."
            )
        if target == "member":
            if not member_id:
                raise ToolError("target 'member' needs member_id.")
            self._brief(name, member_id)

        def box() -> Optional[tuple[float, float, float, float]]:
            board = self._board()
            margin = 16.0
            label = 28.0 * float(board.zoom)
            if target == "member":
                rect = board.member_screen_rect(member_id)
                if rect is None:
                    raise ToolError("That node is not laid out yet; try again in a moment.")
                return rect[0] - margin, rect[1] - margin - label, rect[2] + margin, rect[3] + margin
            if target == "graph":
                rects = [
                    r
                    for r in (board.member_screen_rect(mid) for mid in board.model.members)
                    if r is not None
                ]
                if not rects:
                    return None
                return (
                    min(r[0] for r in rects) - 2 * margin,
                    min(r[1] for r in rects) - 2 * margin - label,
                    max(r[2] for r in rects) + 2 * margin,
                    max(r[3] for r in rects) + 2 * margin,
                )
            return None

        def on_board(rect: Optional[tuple[float, float, float, float]]) -> bool:
            board_rect = self._board().board_screen_rect()
            if rect is None or board_rect is None:
                return True
            return (
                rect[0] >= board_rect[0] - 1
                and rect[1] >= board_rect[1] - 1
                and rect[2] <= board_rect[2] + 1
                and rect[3] <= board_rect[3] + 1
            )

        if target in ("graph", "member"):
            if not self.frame(lambda: on_board(box())):
                # Part of it is off the board: bring the whole graph into view first.
                self.frame(lambda: self._board().fit_view())
                self.wait_frames(4)
        holder: dict[str, Any] = {}
        arrived = threading.Event()

        def request() -> Optional[tuple[float, float, float, float]]:
            capture.request_frame(lambda frame: (holder.__setitem__("frame", frame), arrived.set()))
            return box()

        crop = self.frame(request)
        if not arrived.wait(5.0):
            raise ToolError("The canvas did not hand over a frame. Is its viewport shown? Try again.")
        frame: capture.Frame = holder["frame"]
        left, top, right, bottom = frame.clamp(crop)
        if right - left < 2 or bottom - top < 2:
            left, top, right, bottom = frame.clamp(None)
        png = frame.png((left, top, right, bottom))
        return png, {
            "graph": name,
            "target": target,
            "width": right - left,
            "height": bottom - top,
            "viewport": [frame.width, frame.height],
            "bytes": len(png),
        }

    # --- graph files and lifecycle ---

    def list_graphs(self) -> dict[str, Any]:
        home = self.graphs_home()
        running = self.runners.running_graphs()
        try:
            files = sorted(p for p in home.glob(f"*{GRAPH_SUFFIX}") if p.is_file() and not p.name.startswith("."))
        except OSError:
            files = []
        graphs = []
        for path in files:
            try:
                stat = path.stat()
                modified = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds")
                size = stat.st_size
            except OSError:
                modified, size = "", 0
            graphs.append(
                {
                    "name": path.stem,
                    "path": str(path),
                    "running": path.stem in running,
                    "status": running.get(path.stem, "not running"),
                    "modified": modified,
                    "bytes": size,
                }
            )
        return {
            "home": str(home),
            "graphs": graphs,
            "running": [g for g in running],
            "not_responding": self.runners.not_responding(),
        }

    @staticmethod
    def _graph_name(name: str) -> str:
        text = str(name or "").strip()
        if text.lower().endswith(GRAPH_SUFFIX):
            text = text[: -len(GRAPH_SUFFIX)]
        if not text or any(ch in text for ch in '/\\:*?"<>|') or text.startswith("."):
            raise ToolError(
                f"{name!r} is not a graph name. Use a plain name such as 'bug-intake' "
                "(no folders); graphs live in the graphs home. Call list_graphs to see them."
            )
        return text

    def _started(self, name: str, started: Mapping[str, Any]) -> dict[str, Any]:
        state = self.runners.state(name)
        return {
            "graph": name,
            "name": name,
            "path": state.path,
            "members": len(_records(state.document)),
            "cables": len(state.document.get("connections") or []),
            "started": bool(started.get("started")),
            "runner_id": str(started.get("runner_id") or state.runner_id),
        }

    def open_graph(self, graph: str) -> dict[str, Any]:
        """Start the runner of a saved graph (no-op when it already runs)."""
        stem = self._graph_name(graph)
        path = self.graphs_home() / f"{stem}{GRAPH_SUFFIX}"
        if not path.is_file():
            raise ToolError(
                f"There is no graph file {path.name} in the graphs home, so nothing was started. "
                "Call list_graphs for the names, or new_graph to create one."
            )
        return self._started(stem, self.runners.start(stem, create=False))

    def new_graph(self, graph: str) -> dict[str, Any]:
        """Create an empty graph file and start its runner."""
        stem = self._graph_name(graph)
        path = self.graphs_home() / f"{stem}{GRAPH_SUFFIX}"
        if path.exists():
            raise ToolError(
                f"{path.name} already exists. Pick another name, or open_graph to run it."
            )
        return self._started(stem, self.runners.start(stem, create=True))

    def close_graph(self, graph: str) -> dict[str, Any]:
        """Stop a graph's runner (its back-ends stop too); the file stays."""
        name = self.runners.check_graph(graph)
        running = self.runners.running_graphs()
        if name not in running and name not in self.runners.not_responding():
            raise ToolError(
                f"No graph runner is running for {name!r}, so there is nothing to close. {self.runners.running_text()}"
            )
        result = self.runners.stop(name)
        return {"graph": name, "stopped": bool(result.get("stopped"))}

    def save_graph(self, graph: str, name: Optional[str], overwrite: bool) -> dict[str, Any]:
        """Save the live graph (design ``save``); with ``name``, also write a copy under that name."""
        running = self._running(graph)
        target: Optional[Path] = None
        if name:
            stem = self._graph_name(name)
            target = self.graphs_home() / f"{stem}{GRAPH_SUFFIX}"
            own = self.runners.state(running).path
            if stem != running and target.exists() and not overwrite:
                raise ToolError(
                    f"{target.name} already exists. Pick another name, or pass overwrite=true to replace it."
                )
            if stem == running or (own and Path(own).resolve() == target.resolve()):
                target = None
        result = self._design(running, rp.design_save, "saving the graph")
        state = self.runners.state(running, at_least=int(result.get("rev") or 0))
        out: dict[str, Any] = {
            "graph": running,
            "name": running,
            "path": state.path,
            "members": len(_records(state.document)),
            "cables": len(state.document.get("connections") or []),
            "rev": result.get("rev"),
        }
        if target is not None:
            if target.exists():
                # Another graph's file is about to be replaced: keep what it held.
                self.backup_file(target)
            try:
                shutil.copyfile(state.path, target)
            except OSError as exc:
                raise ToolError(
                    f"{running!r} was saved, but the copy {target.name} could not be written ({exc})."
                ) from exc
            out["copy"] = {"name": target.stem, "path": str(target)}
        return out

    # --- backup ---

    def backup_graph(self, graph: str) -> Optional[str]:
        """Copy the graph's file aside before the first change of this Engine
        session. Returns the backup path the first time, else None.

        The path counts as backed up only once the copy exists, and the lock
        is held while copying, so a failed copy is retried by the next call
        and a second call cannot change the graph before the first copy ends.
        """
        name = self._running(graph)
        path = Path(self.runners.state(name).path)
        key = str(path)
        with self._lock:
            if key in self._backed_up:
                return None
            if not path.is_file():
                self._backed_up.add(key)
                return None
            target = self._copy_aside(path)
            self._backed_up.add(key)
        return str(target)

    def backup_file(self, path: Path) -> Optional[str]:
        """Copy ``path`` aside before something replaces it. None when absent."""
        path = Path(path)
        with self._lock:
            if not path.is_file():
                return None
            return str(self._copy_aside(path))

    @staticmethod
    def _copy_aside(path: Path) -> Path:
        """``graphs/.mcp-backup/<UTC timestamp>-<name>``; never replaces a backup."""
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        folder = path.parent / BACKUP_DIR
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{stamp}-{path.name}"
        number = 1
        while target.exists():
            target = folder / f"{stamp}-{number}-{path.name}"
            number += 1
        shutil.copy2(path, target)
        return target


def _parameter_notes(directory: Optional[Path]) -> dict[str, str]:
    """``NAME -> comment`` from a node's ``parameters.yaml`` (``- NAME # comment``)."""
    notes: dict[str, str] = {}
    if directory is None:
        return notes
    path = directory / "parameters.yaml"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return notes
    for line in lines:
        body, _, comment = line.partition("#")
        name = body.strip().lstrip("-").strip()
        if name and comment.strip():
            notes[name] = comment.strip()
    return notes
