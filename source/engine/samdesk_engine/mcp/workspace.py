"""The MCP server's hands on the canvas.

Every method here is called on an MCP worker thread. Anything that reads or
changes Dear PyGui, the graph model, or the board is a small ``_f_*`` function
handed to ``Engine.call_on_frame``; file and Redis reads stay on the calling
thread. The Engine never imports the canvas, so the board is reached as
``engine.panel("canvas").board`` and used through its public methods.
"""

from __future__ import annotations

import json
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from samdesk_contracts.actions import ActionError, find_action
from samdesk_contracts.chrome import canonical_node_name, costume_for
from samdesk_contracts.discovery import iter_node_manifests
from samdesk_contracts.node_logging import last_fe_error
from samdesk_contracts.parameters import coerce_parameters, normalize_parameters
from samdesk_ui import capture
from samdesk_ui.cables import kinds_compatible, pin_tag

from samdesk_engine.mcp import arrange as layout_math
from samdesk_engine.mcp import describe as describe_math
from samdesk_engine.mcp import face

FRAME_TIMEOUT = 10.0
# Hosting a node or switching a graph talks to Redis and builds front-ends.
SLOW_FRAME_TIMEOUT = 60.0
BACKUP_DIR = ".mcp-backup"
NODE_PREFIX = "samdesk::"
# Saved pin names and kinds that seat on their replacement at load.
_SEATS_ON = {
    "why": "work_order",
    "whatwhy": "work_order",
    "where": "task",
    "wildcard": "when",
    "poll": "when",
    "git": "repo",
    "gh": "repo",
}


class ToolError(Exception):
    """A tool could not do what was asked. The message tells the model how to recover."""


def node_tag(member_id: str) -> str:
    return f"{NODE_PREFIX}{member_id}"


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


class Workspace:
    def __init__(self, engine: Any) -> None:
        self.engine = engine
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
            raise ToolError("This Engine hosts no canvas board, so there is no graph to work on.")
        return board

    def wait_frames(self, count: int = 2, timeout: float = 5.0) -> None:
        """Let the frame loop render ``count`` more frames."""
        target = int(self.engine.frames) + int(count)
        deadline = time.monotonic() + timeout
        while int(self.engine.frames) < target and time.monotonic() < deadline:
            time.sleep(0.005)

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

    # --- graph snapshot ---

    def _f_snapshot(self) -> dict[str, Any]:
        board = self._board()
        members = []
        for member in board.model.members.values():
            tag = member.hosted_tag()
            live = member.read_live_parameters() if member.is_hosted() else {}
            width, height = board.member_world_size(member)
            members.append(
                {
                    "member_id": member.member_id,
                    "node": member.name,
                    "nickname": member.nickname,
                    "position": [float(member.position[0]), float(member.position[1])],
                    "size": [round(width, 1), round(height, 1)],
                    "parameters": {**member.parameters, **live},
                    "declared": list(member.spec.parameters or ()),
                    "hosted": bool(member.is_hosted()),
                    "backends": [str(ep) for ep in (member.spec.backends or ()) if ep],
                    "live_pins": face.read_pins(tag),
                    "face": face.read_face(tag),
                    "error": last_fe_error(tag),
                }
            )
        cables = [
            {
                "src": {"member": c["src"]["member_id"], "pin": c["src"]["name"]},
                "dst": {"member": c["dst"]["member_id"], "pin": c["dst"]["name"]},
                "kind": c["kind"],
            }
            for c in board.cables.export_connections()
        ]
        not_installed = sorted(
            {str(r.get("node_name") or "?") for r in board.model.opaque_members.values()}
        )
        return {
            "path": str(board.model.path),
            "saves_blocked": str(board.model.saves_blocked or ""),
            "members": members,
            "cables": cables,
            "not_installed": not_installed,
            "zoom": float(board.zoom),
        }

    def graph(self) -> dict[str, Any]:
        """The open graph: path, dirty flag, members with live state, and cables."""
        raw = self.frame(self._f_snapshot)
        catalog = self.catalog()
        running = self._running_backends()
        members = []
        for m in raw["members"]:
            entry = catalog.get(m["node"], {})
            declared = {(p["name"], p["role"]): p for p in entry.get("pins", [])}
            pins = [
                {
                    "name": pin["name"],
                    "kind": pin["kind"],
                    "role": pin["role"],
                    "required": bool(declared.get((pin["name"], pin["role"]), {}).get("required")),
                }
                for pin in m["live_pins"]
            ]
            status = m["face"]["status"]
            members.append(
                {
                    "member_id": m["member_id"],
                    "node": m["node"],
                    "nickname": m["nickname"],
                    "position": m["position"],
                    "size": m["size"],
                    "parameters": m["parameters"],
                    "status": status["text"],
                    "tone": status["tone"],
                    "error": m["error"],
                    "hosted": m["hosted"],
                    "backend": self._backend_state(m, running),
                    "pins": pins,
                    "summary": entry.get("summary", ""),
                }
            )
        dirty, reasons = self._dirty(raw)
        return {
            "path": raw["path"],
            "name": Path(raw["path"]).stem,
            "dirty": dirty,
            "unsaved_changes": reasons,
            "members": members,
            "cables": raw["cables"],
            "not_installed": raw["not_installed"],
        }

    def describe(self) -> dict[str, Any]:
        return describe_math.describe(self.graph())

    def _dirty(self, raw: Mapping[str, Any]) -> tuple[bool, list[str]]:
        """Compare the live graph with its file. Reasons are short and capped."""
        path = Path(raw["path"])
        try:
            document = json.loads(path.read_text(encoding="utf-8") or "{}")
        except FileNotFoundError:
            return True, ["the graph has never been saved"]
        except (OSError, ValueError) as exc:
            return True, [f"the file cannot be read ({exc})"]
        records = document.get("members") if isinstance(document, dict) else None
        if isinstance(records, list):
            records = {str(r.get("member_id")): r for r in records if isinstance(r, dict)}
        if not isinstance(records, dict):
            return True, ["the file is not a graph"]
        reasons: list[str] = []
        hosted_ids = set()
        for m in raw["members"]:
            hosted_ids.add(m["member_id"])
            label = describe_math.quoted(m)
            record = records.get(m["member_id"])
            if not isinstance(record, dict):
                reasons.append(f"{label} is not in the file")
                continue
            saved_nick = " ".join(str(record.get("nickname") or "").split())
            if not saved_nick or canonical_node_name(saved_nick) == m["node"]:
                saved_nick = m["node"]
            if saved_nick != m["nickname"]:
                reasons.append(f"{label} was renamed")
            position = record.get("position") or [0.0, 0.0]
            try:
                moved = (
                    abs(float(position[0]) - m["position"][0]) > 0.5
                    or abs(float(position[1]) - m["position"][1]) > 0.5
                )
            except (TypeError, ValueError, IndexError):
                moved = True
            if moved:
                reasons.append(f"{label} moved")
            saved = normalize_parameters(
                record.get("parameters") if isinstance(record.get("parameters"), dict) else None,
                tuple(m["declared"]) or None,
            )
            live = {k: v for k, v in m["parameters"].items() if str(v) != ""}
            saved = {k: v for k, v in saved.items() if str(v) != ""}
            if live != saved:
                changed = sorted(k for k in set(live) | set(saved) if live.get(k) != saved.get(k))
                reasons.append(f"{label} parameters changed ({', '.join(changed)})")
        opaque = set(records) - hosted_ids
        gone = [k for k in opaque if canonical_node_name(str(records[k].get("node_name") or "")) in self.catalog()]
        if gone:
            reasons.append(f"{len(gone)} member(s) in the file are no longer on the board")

        def key(src: str, src_pin: str, dst: str, dst_pin: str) -> tuple[str, str, str, str]:
            return src, _SEATS_ON.get(src_pin, src_pin), dst, _SEATS_ON.get(dst_pin, dst_pin)

        live_cables = {
            key(c["src"]["member"], c["src"]["pin"], c["dst"]["member"], c["dst"]["pin"])
            for c in raw["cables"]
        }
        saved_cables = set()
        for conn in document.get("connections") or []:
            try:
                src, dst = conn["src"], conn["dst"]
                if src["member_id"] in hosted_ids and dst["member_id"] in hosted_ids:
                    saved_cables.add(key(src["member_id"], src["name"], dst["member_id"], dst["name"]))
            except (TypeError, KeyError):
                continue
        if live_cables != saved_cables:
            added, cut = len(live_cables - saved_cables), len(saved_cables - live_cables)
            reasons.append(f"cables changed ({added} new, {cut} cut)")
        return bool(reasons), reasons[:12]

    # --- back-ends (Redis, off the frame thread) ---

    def _running_backends(self) -> Optional[dict[tuple[str, str], dict[str, str]]]:
        """``(endpoint, member_id)`` -> registry row, or None when Redis cannot be read."""
        try:
            from samdesk_contracts import SupervisorClient

            client = SupervisorClient()
            if not client.redis_ok():
                return None
            rows: dict[tuple[str, str], dict[str, str]] = {}
            for entry in client.list_running():
                endpoint = (entry.get("node_endpoint") or "").strip()
                try:
                    member = str(coerce_parameters(entry.get("parameters")).get("MEMBER_ID") or "")
                except Exception:
                    member = ""
                rows[(endpoint, member.strip())] = entry
            return rows
        except Exception:
            return None

    @staticmethod
    def _backend_state(member: Mapping[str, Any], running: Optional[Mapping]) -> dict[str, Any]:
        endpoints = list(member.get("backends") or [])
        if not endpoints:
            return {"state": "none", "endpoints": []}
        if running is None:
            return {"state": "unknown", "endpoints": endpoints, "detail": "Redis unreachable"}
        up = [ep for ep in endpoints if (ep, member["member_id"]) in running]
        return {
            "state": "running" if len(up) == len(endpoints) else "not running",
            "endpoints": endpoints,
        }

    @staticmethod
    def _runners_from_redis(client: Any, now: datetime) -> list[dict[str, Any]]:
        """Runners as Redis shows them (``RUNNER:GRAPHS`` and each
        ``RUNNER:HB:<graph>``), for an Engine whose Supervisor is not the one
        running them. No uptime or back-ends: only the owner knows those."""
        from samdesk_contracts.runner import protocol as rp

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

    # --- members ---

    def _member(self, graph: Mapping[str, Any], member_id: str) -> dict[str, Any]:
        for member in graph["members"]:
            if member["member_id"] == member_id:
                return member
        known = "; ".join(
            f"{m['member_id']} = {describe_math.quoted(m)}" for m in graph["members"][:30]
        )
        raise ToolError(
            f"No member with id {member_id!r} on the open graph. "
            + (f"Members: {known}." if known else "The board is empty; call add_node first.")
        )

    def _f_member_brief(self, member_id: str) -> Optional[dict[str, Any]]:
        member = self._board().model.members.get(member_id)
        if member is None:
            return None
        return {
            "member_id": member.member_id,
            "node": member.name,
            "nickname": member.nickname,
            "tag": member.hosted_tag(),
            "hosted": bool(member.is_hosted()),
        }

    def member_brief(self, member_id: str) -> dict[str, Any]:
        brief = self.frame(self._f_member_brief, str(member_id))
        if brief is None:
            self._member(self.graph(), str(member_id))  # raises with the member list
            raise ToolError(f"No member with id {member_id!r}.")
        return brief

    def read_node(self, member_id: str) -> dict[str, Any]:
        graph = self.graph()
        member = self._member(graph, member_id)
        snapshot = self.frame(lambda: face.read_face(node_tag(member_id)))
        return {
            "member_id": member_id,
            "node": member["node"],
            "nickname": member["nickname"],
            "title": snapshot["title"],
            "caption": snapshot["caption"],
            "status": snapshot["status"],
            "lamps": snapshot["lamps"],
            "lists": snapshot["lists"],
            "texts": snapshot["texts"],
            "buttons": snapshot["buttons"],
            "inputs": snapshot["inputs"],
            "combos": snapshot["combos"],
            "parameters": member["parameters"],
            "backend": member["backend"],
            "last_error": member["error"],
            "hosted": member["hosted"],
            "truncated": snapshot["truncated"],
        }

    def add_node(
        self,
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

        def run() -> dict[str, Any]:
            board = self._board()
            where = position
            if where is None:
                where = self._f_auto_place(board, entry)
            member = board.add_node(
                entry["name"],
                position=(float(where[0]), float(where[1])),
                parameters=values or None,
                nickname=label,
            )
            return {
                "member_id": member.member_id,
                "node": member.name,
                "nickname": member.nickname,
                "position": [float(member.position[0]), float(member.position[1])],
                "hosted": bool(member.is_hosted()),
            }

        added = self.frame(run, timeout=SLOW_FRAME_TIMEOUT)
        if position is None and added["hosted"]:
            # The size was a guess until the node laid out. Now that it has,
            # step it clear of anything it landed on.
            self.wait_frames(2)
            added["position"] = self.frame(lambda: self._f_settle(added["member_id"]))
        return added

    def _f_settle(self, member_id: str) -> list[float]:
        board = self._board()
        member = board.model.members.get(member_id)
        if member is None:
            return [0.0, 0.0]
        size = board.member_world_size(member)
        x, y = float(member.position[0]), float(member.position[1])
        taken = []
        for other in board.model.members.values():
            if other is member:
                continue
            width, height = board.member_world_size(other)
            ox, oy = float(other.position[0]), float(other.position[1])
            taken.append((ox, oy, ox + width, oy + height))
        spot = layout_math.free_slot(size, taken, (x, y))
        if spot != (x, y):
            board.move_members({member_id: spot})
        return [float(member.position[0]), float(member.position[1])]

    def _f_auto_place(self, board: Any, entry: Mapping[str, Any]) -> tuple[float, float]:
        """Right of a member that can feed this node, left of one it can feed,
        else the first free grid slot. Never on top of another node."""
        spec = self._specs.get(entry["name"])
        size = (
            float(getattr(spec, "default_width", 320)) + 24.0,
            float(getattr(spec, "default_height", 120)) + 64.0,
        )
        taken = []
        feeders: list[tuple[float, float, float]] = []
        fed: list[tuple[float, float, float]] = []
        wants = {p["kind"] for p in entry["pins"] if p["role"] == "in"}
        gives = {p["kind"] for p in entry["pins"] if p["role"] == "out"}
        for member in board.model.members.values():
            width, height = board.member_world_size(member)
            x, y = float(member.position[0]), float(member.position[1])
            taken.append((x, y, x + width, y + height))
            pins = face.read_pins(member.hosted_tag())
            if wants & {p["kind"] for p in pins if p["role"] == "out"}:
                feeders.append((x + width, y, x))
            if gives & {p["kind"] for p in pins if p["role"] == "in"}:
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

    def remove_node(self, member_id: str) -> dict[str, Any]:
        brief = self.member_brief(member_id)
        removed = self.frame(
            lambda: self._board().delete_members([member_id]), timeout=SLOW_FRAME_TIMEOUT
        )
        if member_id not in removed:
            raise ToolError(f"{member_id} could not be removed; call get_graph to see the board.")
        return brief

    def rename_node(self, member_id: str, nickname: str) -> dict[str, Any]:
        brief = self.member_brief(member_id)
        label = " ".join(str(nickname or "").split())
        if not label:
            raise ToolError("nickname must not be blank.")
        new = self.frame(lambda: self._board().rename_member(member_id, label))
        return {**brief, "nickname": new, "previous": brief["nickname"]}

    def set_parameters(self, member_id: str, parameters: Mapping[str, Any]) -> dict[str, Any]:
        brief = self.member_brief(member_id)
        values = self._check_parameters(self._entry(brief["node"]), parameters)
        if not values:
            raise ToolError("parameters is empty; pass at least one {name: value}.")
        after = self.frame(
            lambda: self._board().set_member_parameters(member_id, values),
            timeout=SLOW_FRAME_TIMEOUT,
        )
        return {**brief, "parameters": dict(after), "changed": sorted(values)}

    # --- cables ---

    def _pin(self, graph: Mapping[str, Any], member_id: str, pin: str, role: str) -> tuple[dict, dict]:
        member = self._member(graph, member_id)
        wanted = str(pin or "").strip()
        for candidate in member["pins"]:
            if candidate["name"] == wanted and candidate["role"] == role:
                return member, candidate
        side = "output" if role == "out" else "input"
        options = [
            f"{p['name']} ({p['kind']})" for p in member["pins"] if p["role"] == role
        ]
        other = [p["name"] for p in member["pins"] if p["role"] != role and p["name"] == wanted]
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

    def connect(self, src_member_id: str, src_pin: str, dst_member_id: str, dst_pin: str) -> dict[str, Any]:
        graph = self.graph()
        src_member, src = self._pin(graph, src_member_id, src_pin, "out")
        dst_member, dst = self._pin(graph, dst_member_id, dst_pin, "in")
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
        linked, note = self.frame(
            lambda: self._board().connect(
                pin_tag(node_tag(src_member_id), src["name"], "out"),
                pin_tag(node_tag(dst_member_id), dst["name"], "in"),
            )
        )
        if not linked:
            raise ToolError(f"The cable was refused: {note}")
        return {
            "src": {"member": src_member_id, "pin": src["name"]},
            "dst": {"member": dst_member_id, "pin": dst["name"]},
            "kind": src["kind"],
            "note": note,
            "labels": [describe_math.quoted(src_member), describe_math.quoted(dst_member)],
        }

    def disconnect(self, src_member_id: str, src_pin: str, dst_member_id: str, dst_pin: str) -> dict[str, Any]:
        graph = self.graph()
        src_member, src = self._pin(graph, src_member_id, src_pin, "out")
        dst_member, dst = self._pin(graph, dst_member_id, dst_pin, "in")
        cut = self.frame(
            lambda: self._board().disconnect(
                pin_tag(node_tag(src_member_id), src["name"], "out"),
                pin_tag(node_tag(dst_member_id), dst["name"], "in"),
            )
        )
        if not cut:
            raise ToolError(
                f"There is no cable from {describe_math.quoted(src_member)}.{src['name']} to "
                f"{describe_math.quoted(dst_member)}.{dst['name']}. Call get_graph for the cables."
            )
        return {
            "src": {"member": src_member_id, "pin": src["name"]},
            "dst": {"member": dst_member_id, "pin": dst["name"]},
            "kind": src["kind"],
            "labels": [describe_math.quoted(src_member), describe_math.quoted(dst_member)],
        }

    # --- actions ---

    def actions(self, member_id: str) -> dict[str, Any]:
        brief = self.member_brief(member_id)
        entry = self._entry(brief["node"])
        return {**{k: brief[k] for k in ("member_id", "node", "nickname")}, "actions": entry["actions"]}

    def find_action(self, member_id: str, action: str) -> tuple[dict[str, Any], Any]:
        brief = self.member_brief(member_id)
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
        try:
            kwargs = action.check_args(args)
            fn = action.resolve()
        except ActionError as exc:
            raise ToolError(str(exc)) from exc
        if not brief["hosted"]:
            raise ToolError(f"{brief['node']} is not hosted on the board, so its actions cannot run.")
        return _plain(self.frame(lambda: fn(brief["tag"], **kwargs), timeout=SLOW_FRAME_TIMEOUT))

    # --- layout and view ---

    def arrange(self) -> dict[str, Any]:
        graph = self.graph()
        sizes = {m["member_id"]: (m["size"][0], m["size"][1]) for m in graph["members"]}
        current = {m["member_id"]: (m["position"][0], m["position"][1]) for m in graph["members"]}
        edges = [(c["src"]["member"], c["dst"]["member"]) for c in graph["cables"]]
        placed = layout_math.arrange(sizes, edges, current)

        def run() -> None:
            board = self._board()
            board.move_members(placed)
            board.fit_view()

        self.frame(run)
        self.wait_frames(3)
        return {
            "positions": [
                {
                    "member_id": m["member_id"],
                    "nickname": m["nickname"],
                    "position": [placed[m["member_id"]][0], placed[m["member_id"]][1]],
                }
                for m in graph["members"]
            ]
        }

    def screenshot(self, target: str, member_id: Optional[str]) -> tuple[bytes, dict[str, Any]]:
        if target == "member":
            if not member_id:
                raise ToolError("target 'member' needs member_id.")
            self.member_brief(member_id)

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
            "target": target,
            "width": right - left,
            "height": bottom - top,
            "viewport": [frame.width, frame.height],
            "bytes": len(png),
        }

    # --- graph files ---

    def _f_files(self) -> dict[str, Any]:
        board = self._board()
        return {
            "home": str(board.graphs_home()),
            "open": str(board.graph_path()),
            "choices": [str(p) for p in board.graph_choices()],
        }

    def list_graphs(self) -> dict[str, Any]:
        files = self.frame(self._f_files)
        graphs = []
        for raw in files["choices"]:
            path = Path(raw)
            try:
                stat = path.stat()
                modified = datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds")
                size = stat.st_size
            except OSError:
                modified, size = "", 0
            graphs.append(
                {
                    "name": path.stem,
                    "path": raw,
                    "open": raw == files["open"],
                    "modified": modified,
                    "bytes": size,
                }
            )
        return {"home": files["home"], "open": files["open"], "graphs": graphs}

    @staticmethod
    def _graph_name(name: str) -> str:
        text = str(name or "").strip()
        if text.lower().endswith(".json"):
            text = text[:-5]
        if not text or any(ch in text for ch in '/\\:*?"<>|') or text.startswith("."):
            raise ToolError(
                f"{name!r} is not a graph name. Use a plain name such as 'bug-intake' "
                "(no folders); graphs live in the graphs home. Call list_graphs to see them."
            )
        return text

    def _refuse_if_dirty(self, discard_changes: bool) -> None:
        if discard_changes:
            return
        graph = self.graph()
        if graph["dirty"]:
            raise ToolError(
                f"The open graph ‘{graph['name']}’ has unsaved changes "
                f"({'; '.join(graph['unsaved_changes'][:4])}). Call save_graph first, "
                "or pass discard_changes=true to leave them behind."
            )

    def _switch(self, fn: Callable[[Any], None]) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            board = self._board()
            try:
                fn(board)
            except Exception as exc:  # GraphError, OSError: the open graph is intact
                if type(exc).__name__ in ("GraphError", "OSError", "PermissionError", "FileNotFoundError"):
                    return {"error": str(exc)}
                raise
            return {
                "path": str(board.graph_path()),
                "members": len(board.model.members),
                "cables": len(board.model.connections),
            }

        result = self.frame(run, timeout=SLOW_FRAME_TIMEOUT)
        if "error" in result:
            raise ToolError(f"{result['error']}. The open graph is unchanged. Call list_graphs for valid names.")
        self.wait_frames(3)
        result["name"] = Path(result["path"]).stem
        return result

    def open_graph(self, name: str, discard_changes: bool) -> dict[str, Any]:
        stem = self._graph_name(name)
        self._refuse_if_dirty(discard_changes)
        return self._switch(lambda board: board.load_graph(self._path_for(board, stem)))

    def new_graph(self, name: str, discard_changes: bool) -> dict[str, Any]:
        stem = self._graph_name(name)
        self._refuse_if_dirty(discard_changes)
        return self._switch(lambda board: board.new_graph(self._path_for(board, stem)))

    def save_graph(self, name: Optional[str], overwrite: bool) -> dict[str, Any]:
        if not name:

            def save_open(board: Any) -> None:
                if board.model.saves_blocked:
                    raise ToolError(
                        f"Saving this graph is blocked ({board.model.saves_blocked}), so nothing "
                        "was written. Call save_graph with a name to save a copy instead."
                    )
                board.save_graph()

            return self._switch(save_open)
        stem = self._graph_name(name)

        def save_as(board: Any) -> None:
            target = self._path_for(board, stem)
            replaces = target.exists() and target.resolve() != Path(board.graph_path()).resolve()
            if replaces and not overwrite:
                raise ToolError(
                    f"{target.name} already exists. Pick another name, or pass "
                    "overwrite=true to replace it."
                )
            if replaces:
                # Another graph's file is about to be replaced: keep what it held.
                self.backup_file(target)
            board.save_graph_as(target)

        return self._switch(save_as)

    @staticmethod
    def _path_for(board: Any, stem: str) -> Path:
        """``<graphs home>/<stem>.json``. The name is used as given: the board's
        own helper drops everything after a dot, so ``v1.2`` would become ``v1``."""
        return Path(board.graphs_home()) / f"{stem}.json"

    # --- backup ---

    def backup_open_graph(self) -> Optional[str]:
        """Copy the open graph's file aside before the first change of this
        Engine session. Returns the backup path the first time, else None.

        The path counts as backed up only once the copy exists, and the lock
        is held while copying, so a failed copy is retried by the next call
        and a second call cannot change the graph before the first copy ends.
        """
        path = Path(self.frame(lambda: str(self._board().graph_path())))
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
