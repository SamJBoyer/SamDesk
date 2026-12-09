"""The MCP tools: names, descriptions, schemas, and handlers.

A handler takes ``(workspace, args)`` and returns a :class:`ToolResult`. It
runs on an MCP worker thread and reaches the canvas only through
``Workspace`` (which hands frame work to ``Engine.call_on_frame``).
Tool names are snake_case and stable.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from samdesk_contracts.log_session import (
    LOG_SUFFIX,
    read_current_pointer,
    safe_log_stem,
)
from samdesk_contracts.paths import resolve_canvas_logs_root
from samdesk_contracts.trace import find_trace

from samdesk_engine.mcp.describe import quoted
from samdesk_engine.mcp.settings import ENV_READONLY, read_only
from samdesk_engine.mcp.errors import ToolError
from samdesk_engine.mcp.workspace import Workspace

LOG_DEFAULT_LINES = 200
LOG_MAX_LINES = 2000
LOG_TAIL_BYTES = 1024 * 1024
TRACE_DEFAULT_RECORDS = 50
TRACE_MAX_RECORDS = 500
TRACE_MAX_CHARS = 64 * 1024
TRACE_FIELD_CHARS = 4000
WAIT_MAX_SECONDS = 120
WAIT_POLL_SECONDS = 0.1
_SESSION_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}(?:-\d+)?Z$")


@dataclass
class ToolResult:
    """What a tool hands back: one human line, the structured payload, images."""

    summary: str
    data: dict[str, Any]
    images: list[bytes] = field(default_factory=list)
    # Shown on the canvas status strip for a mutating call (default: summary).
    narration: str = ""


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    handler: Callable[[Workspace, dict[str, Any]], ToolResult]
    read_only: bool = True
    destructive: bool = False
    open_world: bool = False
    # Changes a graph's design (the ``graph`` argument): its file is backed up
    # before the first such call of an Engine session.
    changes_graph: bool = False


def _obj(properties: Mapping[str, Any], required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": dict(properties),
        "required": list(required),
        "additionalProperties": False,
    }


def _out(properties: Mapping[str, Any], required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"type": "object", "properties": dict(properties), "required": list(required)}


_STR = {"type": "string"}
_BOOL = {"type": "boolean"}
_INT = {"type": "integer"}
_GRAPH = {
    "type": "string",
    "description": "The graph to act on: its name, the file stem in the graphs home (see list_graphs). "
    "It must have a running runner; the refusal lists the running graphs.",
}
_MEMBER_ID = {"type": "string", "description": "A member id from get_graph or add_node."}
_POSITION = {
    "type": "array",
    "items": {"type": "number"},
    "minItems": 2,
    "maxItems": 2,
    "description": "World position [x, y] of the node's top-left corner.",
}
_END = _out({"member": _STR, "pin": _STR}, ("member", "pin"))
_CABLE = _out({"src": _END, "dst": _END, "kind": _STR}, ("src", "dst", "kind"))
_ACTION = _out(
    {
        "name": _STR,
        "summary": _STR,
        "input_schema": {"type": "object"},
        "returns": _STR,
        "read_only": _BOOL,
        "destructive": _BOOL,
        "external": _BOOL,
    },
    ("name", "summary", "input_schema", "read_only", "destructive", "external"),
)
_PIN = _out({"name": _STR, "kind": _STR, "role": {"enum": ["in", "out"]}, "required": _BOOL})
_BACKEND = _out(
    {"state": {"enum": ["none", "running", "not running", "unknown"]}, "endpoints": {"type": "array"}},
    ("state",),
)
_MEMBER = _out(
    {
        "member_id": _STR,
        "node": _STR,
        "nickname": _STR,
        "position": {"type": "array", "items": {"type": "number"}},
        "size": {"type": "array", "items": {"type": "number"}},
        "parameters": {"type": "object"},
        "status": _STR,
        "tone": _STR,
        "error": _STR,
        "model": {"enum": ["ok", "no_model", "error", "pending"]},
        "backend": _BACKEND,
        "pins": {"type": "array", "items": _PIN},
        "summary": _STR,
    },
    ("member_id", "node", "nickname", "position", "parameters", "status", "backend"),
)
_GRAPH_OUT = _out(
    {
        "graph": _STR,
        "path": _STR,
        "name": _STR,
        "status": _STR,
        "rev": _INT,
        "members": {"type": "array", "items": _MEMBER},
        "cables": {"type": "array", "items": _CABLE},
        "not_installed": {"type": "array", "items": _STR},
    },
    ("graph", "path", "members", "cables"),
)
_NODE_OUT = _out(
    {
        "graph": _STR,
        "member_id": _STR,
        "node": _STR,
        "nickname": _STR,
        "member_status": {"enum": ["ok", "no_model", "error", "pending"]},
        "status": _out({"text": _STR, "tone": _STR}, ("text", "tone")),
        "lamps": {"type": "array"},
        "lists": {"type": "array"},
        "state": {"type": "object"},
        "outputs": {"type": "object"},
        "parameters": {"type": "object"},
        "backend": _BACKEND,
        "last_error": _STR,
        "truncated": _BOOL,
    },
    ("graph", "member_id", "node", "nickname", "status", "lamps", "lists", "parameters", "backend"),
)
_SWITCH_OUT = _out(
    {
        "graph": _STR,
        "path": _STR,
        "name": _STR,
        "members": _INT,
        "cables": _INT,
        "started": _BOOL,
        "runner_id": _STR,
    },
    ("graph", "path", "name"),
)


# --- handlers ---


def _list_catalog(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    nodes = list(ws.catalog().values())
    return ToolResult(
        f"{len(nodes)} nodes: {', '.join(n['name'] for n in nodes)}", {"nodes": nodes}
    )


def _get_graph(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    graph = ws.graph(args["graph"])
    return ToolResult(
        f"‘{graph['name']}’: {len(graph['members'])} nodes, {len(graph['cables'])} cables "
        f"(runner {graph['status']}, design rev {graph['rev']})",
        graph,
    )


def _describe_graph(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    described = ws.describe(args["graph"])
    return ToolResult(described["text"], described)


def _adjusted_note(adjusted: dict[str, dict[str, str]]) -> str:
    """A short sentence naming each parameter the node changed, or nothing."""
    if not adjusted:
        return ""
    parts = ", ".join(
        f"{name} asked {a['requested']}, kept {a['effective']}" for name, a in sorted(adjusted.items())
    )
    return f" Adjusted by the node (see parameters for the effective values): {parts}."


def _add_node(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    added = ws.add_node(
        args["graph"], args["node"], args["nickname"], args.get("position"), args.get("parameters")
    )
    text = f"added {added['node']} ‘{added['nickname']}’ to {added['graph']}"
    if added["member_status"] == "no_model":
        text += " (its node has no model yet, so it does not run in the runner)"
    elif added["member_status"] == "error":
        text += f" (its model failed to build: {added['error']})"
    text += _adjusted_note(added["adjusted"])
    return ToolResult(text, added)


def _remove_node(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    removed = ws.remove_node(args["graph"], args["member_id"])
    data = {k: removed[k] for k in ("graph", "member_id", "node", "nickname", "rev")}
    return ToolResult(f"removed {removed['node']} ‘{removed['nickname']}’ from {removed['graph']}", data)


def _connect(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    cable = ws.connect(
        args["graph"], args["src_member_id"], args["src_pin"], args["dst_member_id"], args["dst_pin"]
    )
    labels = cable.pop("labels")
    return ToolResult(
        f"cabled {labels[0]}.{cable['src']['pin']} → {labels[1]}.{cable['dst']['pin']} ({cable['kind']})",
        cable,
    )


def _disconnect(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    cable = ws.disconnect(
        args["graph"], args["src_member_id"], args["src_pin"], args["dst_member_id"], args["dst_pin"]
    )
    labels = cable.pop("labels")
    return ToolResult(
        f"cut {labels[0]}.{cable['src']['pin']} → {labels[1]}.{cable['dst']['pin']}", cable
    )


def _set_parameters(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    result = ws.set_parameters(args["graph"], args["member_id"], args["parameters"])
    data = {k: result[k] for k in ("graph", "member_id", "node", "nickname", "parameters", "adjusted", "changed", "rev")}
    names = ", ".join(sorted(args["parameters"]))
    text = f"set {names} on {result['node']} ‘{result['nickname']}’" + _adjusted_note(result["adjusted"])
    return ToolResult(text, data)


def _rename_node(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    result = ws.rename_node(args["graph"], args["member_id"], args["nickname"])
    data = {k: result[k] for k in ("graph", "member_id", "node", "nickname", "previous", "rev")}
    return ToolResult(
        f"renamed {result['node']} ‘{result['previous']}’ to ‘{result['nickname']}’", data
    )


def _list_actions(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    listed = ws.actions(args["graph"], args["member_id"])
    names = ", ".join(a["name"] for a in listed["actions"]) or "none"
    return ToolResult(f"{listed['node']} ‘{listed['nickname']}’ actions: {names}", listed)


def _call_action(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    brief, action = ws.find_action(args["graph"], args["member_id"], args["action"])
    if read_only() and not action.read_only:
        raise ToolError(
            f"This server is read-only ({ENV_READONLY}=1): {action.name} changes something and "
            "is refused. Read-only actions still work; see list_actions."
        )
    result = ws.call_action(brief, action, args.get("args"))
    shown = json.dumps(result, ensure_ascii=False, default=str)
    if len(shown) > 200:
        shown = shown[:199] + "…"
    who = f"{brief['node']} ‘{brief['nickname']}’"
    return ToolResult(
        f"{action.name} on {who} returned {shown}",
        {
            "graph": brief["graph"],
            "member_id": brief["member_id"],
            "action": action.name,
            "read_only": action.read_only,
            "result": result,
        },
        narration=f"called {action.name} on {who}",
    )


def _read_node(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    node = ws.read_node(args["graph"], args["member_id"])
    lamps = ", ".join(f"{lamp['name']} {lamp['state']}" for lamp in node["lamps"][:6])
    text = f"{node['node']} ‘{node['nickname']}’: {node['status']['text'] or 'no status line'}"
    if lamps:
        text += f"  [{lamps}]"
    return ToolResult(text, node)


def _arrange(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    arranged = ws.arrange(args["graph"])
    return ToolResult(
        f"arranged {len(arranged['positions'])} nodes of {arranged['graph']} left to right", arranged
    )


def _lamps_of(node: dict[str, Any]) -> list[dict[str, Any]]:
    lamps = list(node["lamps"])
    for well in node["lists"]:
        for row in well["rows"]:
            lamps.extend(row.get("lamps") or [])
    return lamps


def _condition_met(ws: Workspace, args: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    member_id = args.get("member_id")
    if not member_id:
        raise ToolError(
            "wait needs graph and member_id plus one of status_contains, text_contains, lamp_state, backend_running."
        )
    node = ws.read_node(args["graph"], member_id)
    checks = []
    if args.get("status_contains") is not None:
        # The member's published status line only, never the rest of its state.
        checks.append(str(args["status_contains"]).casefold() in node["status"]["text"].casefold())
    if args.get("text_contains") is not None:
        shown = json.dumps(node["state"], ensure_ascii=False, default=str)
        haystack = f"{node['status']['text']} {shown}".casefold()
        checks.append(str(args["text_contains"]).casefold() in haystack)
    if args.get("lamp_state") is not None:
        wanted = str(args["lamp_state"])
        lamps = _lamps_of(node)
        name = args.get("lamp")
        if name:
            lamps = [lamp for lamp in lamps if lamp["name"] == name]
        checks.append(any(lamp["state"] == wanted for lamp in lamps))
    if args.get("backend_running") is not None:
        checks.append((node["backend"]["state"] == "running") == bool(args["backend_running"]))
    if not checks:
        raise ToolError("wait needs one of status_contains, text_contains, lamp_state, backend_running.")
    return all(checks), node


def _wait(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    import time

    seconds = min(float(args.get("seconds", 10)), float(WAIT_MAX_SECONDS))
    deadline = time.monotonic() + max(0.0, seconds)
    started = time.monotonic()
    while True:
        met, node = _condition_met(ws, args)
        if met or time.monotonic() >= deadline:
            break
        time.sleep(WAIT_POLL_SECONDS)
    waited = round(time.monotonic() - started, 2)
    text = (
        f"condition met after {waited}s" if met else f"timed out after {waited}s; condition not met"
    )
    return ToolResult(text, {"graph": node["graph"], "met": met, "waited_seconds": waited, "node": node})


def _screenshot(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    target = args.get("target") or ("member" if args.get("member_id") else "viewport")
    png, info = ws.screenshot(args["graph"], target, args.get("member_id"))
    return ToolResult(
        f"{info['width']}x{info['height']} PNG of the {target} of {info['graph']}", info, images=[png]
    )


def _list_graphs(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    listed = ws.list_graphs()
    names = ", ".join(g["name"] + (" (running)" if g["running"] else "") for g in listed["graphs"])
    return ToolResult(f"{len(listed['graphs'])} graphs: {names}", listed)


def _open_graph(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    opened = ws.open_graph(args["graph"])
    verb = "started" if opened["started"] else "was already running:"
    return ToolResult(
        f"graph ‘{opened['name']}’ {verb} {opened['members']} nodes, {opened['cables']} cables",
        opened,
    )


def _new_graph(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    created = ws.new_graph(args["graph"])
    return ToolResult(f"created empty graph ‘{created['name']}’ and started its runner", created)


def _close_graph(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    closed = ws.close_graph(args["graph"])
    return ToolResult(
        f"stopped the runner of ‘{closed['graph']}’; its file is kept"
        if closed["stopped"]
        else f"‘{closed['graph']}’ had no runner to stop",
        closed,
    )


def _save_graph(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    saved = ws.save_graph(args["graph"], args.get("name"), bool(args.get("overwrite", False)))
    text = f"saved graph ‘{saved['name']}’ ({saved['members']} nodes, {saved['cables']} cables)"
    if "copy" in saved:
        text += f"; copy written as ‘{saved['copy']['name']}’ (not started)"
    return ToolResult(text, saved)


def read_log(node: str, lines: int = LOG_DEFAULT_LINES, session: Optional[str] = None) -> dict[str, Any]:
    """Tail of ``output/logs/<session>/<node>.md``. File reads only."""
    root = resolve_canvas_logs_root()
    if session:
        if not _SESSION_RE.match(session):
            raise ToolError(f"{session!r} is not a session id (like 2026-11-16T15-15-12Z).")
        folder = root / session
    else:
        pointer = read_current_pointer()
        if pointer is None:
            raise ToolError("No log session yet: output/logs/CURRENT is missing.")
        session = str(pointer["session"])
        folder = root / session
    path = folder / f"{safe_log_stem(node)}{LOG_SUFFIX}"
    if not path.is_file():
        present = sorted(p.stem for p in folder.glob(f"*{LOG_SUFFIX}")) if folder.is_dir() else []
        raise ToolError(
            f"No log for {node!r} in session {session}. "
            + (f"Logs there: {', '.join(present)}." if present else "That session has no logs.")
        )
    wanted = max(1, min(int(lines), LOG_MAX_LINES))
    size = path.stat().st_size
    with path.open("rb") as handle:
        if size > LOG_TAIL_BYTES:
            handle.seek(size - LOG_TAIL_BYTES)
        text = handle.read().decode("utf-8", errors="replace")
    rows = text.splitlines()
    if size > LOG_TAIL_BYTES and rows:
        rows = rows[1:]  # the first line was cut mid-way
    truncated = len(rows) > wanted or size > LOG_TAIL_BYTES
    rows = rows[-wanted:]
    return {
        "node": safe_log_stem(node),
        "session": session,
        "path": str(path),
        "lines": rows,
        "line_count": len(rows),
        "truncated": truncated,
    }


def _get_logs(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    log = read_log(args["node"], int(args.get("lines", LOG_DEFAULT_LINES)), args.get("session"))
    text = f"last {log['line_count']} lines of {log['node']}.md ({log['session']})"
    if log["truncated"]:
        text += "; older lines not shown"
    return ToolResult(text, log)


def _shorten(value: Any) -> tuple[Any, bool]:
    cut = False
    if isinstance(value, str):
        if len(value) > TRACE_FIELD_CHARS:
            return value[:TRACE_FIELD_CHARS] + "… [cut]", True
        return value, False
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            out[key], was = _shorten(item)
            cut = cut or was
        return out, cut
    if isinstance(value, list):
        items = []
        for item in value:
            short, was = _shorten(item)
            items.append(short)
            cut = cut or was
        return items, cut
    return value, False


def read_trace(agent_id: str, records: int = TRACE_DEFAULT_RECORDS) -> dict[str, Any]:
    """One agent trace, newest records first, capped by count and size."""
    path = find_trace(str(agent_id or "").strip())
    if path is None:
        raise ToolError(
            f"No trace for agent {agent_id!r} under output/Traces. Agent ids come from a "
            "factory's LIST_RUNNING_CLOUD_AGENTS or its log."
        )
    wanted = max(1, min(int(records), TRACE_MAX_RECORDS))
    rows = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    total = len(rows)
    out: list[Any] = []
    used = 0
    truncated = False
    for line in reversed(rows):
        if len(out) >= wanted:
            truncated = True
            break
        try:
            record: Any = json.loads(line)
        except ValueError:
            record = {"unparsed": line}
        record, cut = _shorten(record)
        size = len(json.dumps(record, ensure_ascii=False, default=str))
        if out and used + size > TRACE_MAX_CHARS:
            truncated = True
            break
        used += size
        truncated = truncated or cut
        out.append(record)
    return {
        "agent_id": str(agent_id),
        "path": str(path),
        "records": out,
        "record_count": len(out),
        "total_records": total,
        "truncated": truncated,
    }


def _get_trace(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    trace = read_trace(args["agent_id"], int(args.get("records", TRACE_DEFAULT_RECORDS)))
    text = f"{trace['record_count']} of {trace['total_records']} trace records, newest first"
    if trace["truncated"]:
        text += "; truncated"
    return ToolResult(text, trace)


def _supervisor_status(ws: Workspace, args: dict[str, Any]) -> ToolResult:
    status = ws.supervisor_status()
    return ToolResult(
        f"supervisor {status['supervisor']['state']}, redis {status['redis']}, "
        f"{len(status['backends'])} back-end(s) running, "
        f"{len(status.get('runners') or [])} graph runner(s)",
        status,
    )


# --- the list ---

_CABLE_ARGS = _obj(
    {
        "graph": _GRAPH,
        "src_member_id": {**_MEMBER_ID, "description": "The member the cable leaves (its output pin)."},
        "src_pin": {**_STR, "description": "Name of the output pin, e.g. 'work_order'."},
        "dst_member_id": {**_MEMBER_ID, "description": "The member the cable enters (its input pin)."},
        "dst_pin": {**_STR, "description": "Input pin name on the destination."},
    },
    ("graph", "src_member_id", "src_pin", "dst_member_id", "dst_pin"),
)
_REV = {"rev": _INT, "graph": _STR}

TOOLS: tuple[Tool, ...] = (
    Tool(
        "list_catalog",
        "List the node catalog",
        "List every node that can be added to a SamDesk graph: its name, a one-sentence summary, "
        "kind (machine or cloud), pins (name, cable kind, role in/out, whether required), graph "
        "parameters, public actions with their argument schemas and safety hints, and whether it "
        "runs a back-end process. Call this first, before building anything. Next: list_graphs, "
        "then add_node.",
        _obj({}),
        _out({"nodes": {"type": "array", "items": {"type": "object"}}}, ("nodes",)),
        _list_catalog,
    ),
    Tool(
        "get_graph",
        "Read a graph",
        "Read one running graph as its runner publishes it: file path, runner status, design "
        "revision, every member (id, node, nickname, position, parameters, its one-line status "
        "from the node's published state, back-end state, pins) and every cable as "
        "{src:{member,pin}, dst:{member,pin}, kind}. Use it to get member ids and pin names "
        "before connect, set_parameters, or call_action.",
        _obj({"graph": _GRAPH}, ("graph",)),
        _GRAPH_OUT,
        _get_graph,
    ),
    Tool(
        "describe_graph",
        "Describe a graph in plain English",
        "Explain one running graph in plain English, in data-flow order, using each node's "
        "nickname. Deterministic: the same graph always reads the same. Ends with a 'Needs "
        "attention' list (unconnected required pins, nodes reporting an error, back-ends not "
        "running). Call it after building and always before running anything; show the text to "
        "the user. Fix what 'Needs attention' lists, then call it again.",
        _obj({"graph": _GRAPH}, ("graph",)),
        _out(
            {
                "graph": _STR,
                "text": _STR,
                "needs_attention": {"type": "array", "items": _STR},
                "order": {"type": "array", "items": _STR},
            },
            ("text", "needs_attention", "order"),
        ),
        _describe_graph,
    ),
    Tool(
        "add_node",
        "Add a node",
        "Add one catalog node to a running graph and start its back-end if it has one. The "
        "runner builds it and the reply says whether its model is running. nickname is required: "
        "a short human label ('Bug intake') shown above the node, so the person watching can "
        "follow. Leave position out to have it placed beside the node it connects to, without "
        "overlap. Returns member_id, the node's effective parameters, and `adjusted` "
        "({NAME: {requested, effective}}) for any value the node changed (for example clamped "
        "into its range); check it, the node does not refuse a value it can adjust. Next: "
        "connect its pins, then arrange.",
        _obj(
            {
                "graph": _GRAPH,
                "node": {**_STR, "description": "Catalog name from list_catalog, e.g. 'IssueSelector'."},
                "nickname": {**_STR, "minLength": 1, "description": "Human label for this node."},
                "position": _POSITION,
                "parameters": {
                    "type": "object",
                    "description": "Graph parameters {NAME: value}; names come from list_catalog. Never a secret.",
                },
            },
            ("graph", "node", "nickname"),
        ),
        _out(
            {
                "graph": _STR,
                "member_id": _STR,
                "node": _STR,
                "nickname": _STR,
                "position": {"type": "array"},
                "parameters": {"type": "object"},
                "adjusted": {"type": "object"},
                "member_status": {"enum": ["ok", "no_model", "error", "pending"]},
                "error": _STR,
                "rev": _INT,
            },
            ("graph", "member_id", "node", "nickname"),
        ),
        _add_node,
        read_only=False,
        changes_graph=True,
    ),
    Tool(
        "remove_node",
        "Remove a node",
        "Remove one member from a running graph, with its cables: its model stops and its "
        "back-end process is released. This cannot be undone (a backup of the graph file from "
        "before your first change is kept).",
        _obj({"graph": _GRAPH, "member_id": _MEMBER_ID}, ("graph", "member_id")),
        _out({**_REV, "member_id": _STR, "node": _STR, "nickname": _STR}, ("graph", "member_id")),
        _remove_node,
        read_only=False,
        destructive=True,
        changes_graph=True,
    ),
    Tool(
        "connect",
        "Cable two pins",
        "Run a cable from an output pin to an input pin in a running graph. "
        "Pins connect only to the same cable kind (repo to repo, target to target, "
        "command to command, when to when, work_order to work_order, model to model, task to task, "
        "json to json, folder to folder). An input holds one "
        "cable, so a new one replaces it (work-order inputs keep every output). On an error the "
        "message lists the pins that would fit. Next: arrange, then describe_graph.",
        _CABLE_ARGS,
        _out({**_REV, "src": _END, "dst": _END, "kind": _STR, "note": _STR}, ("graph", "src", "dst", "kind")),
        _connect,
        read_only=False,
        changes_graph=True,
    ),
    Tool(
        "disconnect",
        "Cut a cable",
        "Cut the cable between an output pin and an input pin. Use get_graph to see the cables.",
        _CABLE_ARGS,
        _out({**_REV, "src": _END, "dst": _END, "kind": _STR}, ("graph", "src", "dst")),
        _disconnect,
        read_only=False,
        destructive=True,
        changes_graph=True,
    ),
    Tool(
        "set_parameters",
        "Set a node's graph parameters",
        "Merge {NAME: value} into one member's graph parameters. Only names the node declares "
        "(see list_catalog); an unknown name errors with the valid list. The runner applies "
        "them to the node's model live (a back-end parameter restarts the back-end); its id, "
        "position, nickname, and cables stay. Returns the effective `parameters` after the node "
        "has applied them and `adjusted` ({NAME: {requested, effective}}) for any value the "
        "node changed (for example clamped into its range): check it, the node does not refuse "
        "a value it can adjust. Parameters are not secrets and never hold a credential or a "
        "host path.",
        _obj(
            {
                "graph": _GRAPH,
                "member_id": _MEMBER_ID,
                "parameters": {"type": "object", "description": "{NAME: value} to merge.", "minProperties": 1},
            },
            ("graph", "member_id", "parameters"),
        ),
        _out(
            {**_REV, "member_id": _STR, "node": _STR, "nickname": _STR, "parameters": {"type": "object"}, "adjusted": {"type": "object"}, "changed": {"type": "array"}},
            ("graph", "member_id", "parameters"),
        ),
        _set_parameters,
        read_only=False,
        changes_graph=True,
    ),
    Tool(
        "rename_node",
        "Rename a node",
        "Change a member's nickname, the human label shown above the node and used by "
        "describe_graph. The runner keeps it in the graph file.",
        _obj(
            {"graph": _GRAPH, "member_id": _MEMBER_ID, "nickname": {**_STR, "minLength": 1}},
            ("graph", "member_id", "nickname"),
        ),
        _out({**_REV, "member_id": _STR, "node": _STR, "nickname": _STR, "previous": _STR}, ("graph", "member_id", "nickname")),
        _rename_node,
        read_only=False,
        changes_graph=True,
    ),
    Tool(
        "list_actions",
        "List a node's actions",
        "List the public actions of one member: name, summary, argument schema, what it "
        "returns, and three hints: read_only (changes nothing), destructive (removes or "
        "cancels something), external (reaches outside SamDesk: a GitHub write, a cloud-agent "
        "launch or abort, anything that costs money or opens a pull request). Next: call_action.",
        _obj({"graph": _GRAPH, "member_id": _MEMBER_ID}, ("graph", "member_id")),
        _out(
            {"graph": _STR, "member_id": _STR, "node": _STR, "nickname": _STR, "actions": {"type": "array", "items": _ACTION}},
            ("graph", "member_id", "actions"),
        ),
        _list_actions,
    ),
    Tool(
        "call_action",
        "Call a node action",
        "Call one public action of a member with args matching its schema from list_actions; the "
        "method's real return value comes back under 'result'. Typical flow on a dispatcher: "
        "POLL_REMOTE, wait, LIST_TICKETS, then the send action from list_actions with an id from "
        "that list (SEND_TICKETS on Issue Selector, SEND_TICKET on the other gates). Before calling an action "
        "marked external or destructive, tell the user what it will do. An unknown action or a "
        "bad argument errors with the valid ones. Never repeat a call after a timeout without "
        "reading the node first: the call may have run.",
        _obj(
            {
                "graph": _GRAPH,
                "member_id": _MEMBER_ID,
                "action": {**_STR, "description": "Action name from list_actions, e.g. 'LIST_TICKETS'."},
                "args": {"type": "object", "description": "Arguments for the action; omit when it takes none."},
            },
            ("graph", "member_id", "action"),
        ),
        _out(
            {"graph": _STR, "member_id": _STR, "action": _STR, "read_only": _BOOL, "result": {}},
            ("graph", "member_id", "action", "result"),
        ),
        _call_action,
        read_only=False,
        destructive=True,
        open_world=True,
    ),
    Tool(
        "read_node",
        "Read a node's published state",
        "Read what one node publishes right now: its status line (text and tone), lamps as a "
        "word (success, failure, pending, warning, off) derived from that tone and its "
        "connection phase, lists of records (rows as text), current parameter values, "
        "back-end state, the last error, and the raw `state` object its model exposes (and "
        "`outputs`, the latest value of each output pin). Use it to check the effect of "
        "call_action, or to see why a node is stuck.",
        _obj({"graph": _GRAPH, "member_id": _MEMBER_ID}, ("graph", "member_id")),
        _NODE_OUT,
        _read_node,
    ),
    Tool(
        "arrange",
        "Tidy the layout",
        "Lay a running graph out left to right by cable flow, snapped to the grid, with no "
        "overlap: one `place` per node that moves. Returns the new positions. Call it after "
        "adding and connecting nodes, before screenshot (which shows it only if the canvas is "
        "viewing that graph).",
        _obj({"graph": _GRAPH}, ("graph",)),
        _out({"graph": _STR, "rev": _INT, "positions": {"type": "array", "items": {"type": "object"}}}, ("positions",)),
        _arrange,
        read_only=False,
        changes_graph=True,
    ),
    Tool(
        "wait",
        "Wait for a node",
        f"Wait up to `seconds` (at most {WAIT_MAX_SECONDS}) until a member reaches a state, then "
        "return its read_node snapshot and whether the condition was met. Give graph, member_id "
        "and at least one of: status_contains (text in the member's published STATUS LINE only, "
        "case-insensitive), text_contains (text anywhere in its published state, case-insensitive), "
        "lamp_state (any lamp, or the one named by `lamp`, is success / failure / pending / "
        "warning / off), backend_running (true or false). Use it after POLL_REMOTE or add_node "
        "instead of guessing a delay.",
        _obj(
            {
                "graph": _GRAPH,
                "member_id": _MEMBER_ID,
                "seconds": {"type": "number", "minimum": 0, "maximum": WAIT_MAX_SECONDS, "default": 10},
                "status_contains": _STR,
                "text_contains": _STR,
                "lamp_state": {"enum": ["success", "failure", "pending", "warning", "off"]},
                "lamp": {**_STR, "description": "Lamp name from read_node; any lamp when omitted."},
                "backend_running": _BOOL,
            },
            ("graph", "member_id"),
        ),
        _out({"graph": _STR, "met": _BOOL, "waited_seconds": {"type": "number"}, "node": _NODE_OUT}, ("met", "node")),
        _wait,
    ),
    Tool(
        "screenshot",
        "Screenshot the canvas",
        "Return a PNG of the canvas as the operator sees it. The one tool that needs the "
        "canvas: it works only for the graph the canvas is viewing (any other graph is refused, "
        "naming the one on screen; this server does not switch the view). target 'graph' "
        "(cropped around all nodes; the view is adjusted to fit them), 'member' (one node, give "
        "member_id), or 'viewport' (the whole window). Call it after arrange to check the graph "
        "is tidy and labelled, and to show the user the result.",
        _obj(
            {
                "graph": _GRAPH,
                "target": {"enum": ["graph", "member", "viewport"]},
                "member_id": _MEMBER_ID,
            },
            ("graph",),
        ),
        _out(
            {"graph": _STR, "target": _STR, "width": _INT, "height": _INT, "viewport": {"type": "array"}, "bytes": _INT},
            ("width", "height"),
        ),
        _screenshot,
    ),
    Tool(
        "list_graphs",
        "List saved graphs",
        "List the graph files in the graphs home and which have a running runner (the others "
        "can be started with open_graph). Next: open_graph or new_graph.",
        _obj({}),
        _out(
            {
                "home": _STR,
                "graphs": {"type": "array", "items": {"type": "object"}},
                "running": {"type": "array", "items": _STR},
                "not_responding": {"type": "array", "items": _STR},
            },
            ("graphs",),
        ),
        _list_graphs,
    ),
    Tool(
        "open_graph",
        "Start a saved graph",
        "Start the runner of a saved graph by name (from list_graphs) and wait until it runs; its "
        "back-ends are started. Nothing is closed and the canvas view does not change. Starting "
        "a graph that already runs changes nothing. Next: get_graph.",
        _obj({"graph": {**_STR, "description": "Graph name, e.g. 'default'."}}, ("graph",)),
        _SWITCH_OUT,
        _open_graph,
        read_only=False,
    ),
    Tool(
        "new_graph",
        "Create an empty graph",
        "Create a new, empty graph file with this name and start its runner. Refused when a "
        "graph file with that name exists. Start here when building a workflow from scratch. "
        "Next: add_node.",
        _obj({"graph": {**_STR, "description": "New graph name, e.g. 'bug-intake'."}}, ("graph",)),
        _SWITCH_OUT,
        _new_graph,
        read_only=False,
    ),
    Tool(
        "close_graph",
        "Stop a graph's runner",
        "Stop the runner of a graph and the back-ends of its nodes. The graph file is kept; "
        "open_graph starts it again. Every edit is already in the file, so there is nothing to "
        "save first except parameter values changed by actions (save_graph captures those).",
        _obj({"graph": _GRAPH}, ("graph",)),
        _out({"graph": _STR, "stopped": _BOOL}, ("graph", "stopped")),
        _close_graph,
        read_only=False,
        destructive=True,
    ),
    Tool(
        "save_graph",
        "Save a graph",
        "Ask the runner to write the graph to its file: members, nicknames, positions, live "
        "parameter values, and cables. Every design edit is already written; this also captures "
        "parameter values that actions changed. Give name to also write a copy under another "
        "name in the graphs home (an existing file is replaced only with overwrite=true); the "
        "copy is not started, and the runner keeps working on the original.",
        _obj(
            {
                "graph": _GRAPH,
                "name": {**_STR, "description": "Also write a copy under this name."},
                "overwrite": {**_BOOL, "default": False},
            },
            ("graph",),
        ),
        _SWITCH_OUT,
        _save_graph,
        read_only=False,
        changes_graph=True,
    ),
    Tool(
        "get_logs",
        "Read a session log",
        f"Tail a log of the current Engine session (default {LOG_DEFAULT_LINES} lines, at most "
        f"{LOG_MAX_LINES}): node is 'canvas' (front-ends and the board), 'supervisor' (back-end "
        "launches and exits), 'mcp' (the audit log of these tool calls), 'runner-<graph>' (a "
        "graph runner), or a back-end's name such as 'CursorCloudFactory'. Says when older "
        "lines were left out.",
        _obj(
            {
                "node": {**_STR, "description": "canvas, supervisor, mcp, runner-<graph>, or a back-end name."},
                "lines": {"type": "integer", "minimum": 1, "maximum": LOG_MAX_LINES, "default": LOG_DEFAULT_LINES},
                "session": {**_STR, "description": "Session folder name; the current session when omitted."},
            },
            ("node",),
        ),
        _out(
            {"node": _STR, "session": _STR, "path": _STR, "lines": {"type": "array", "items": _STR}, "line_count": _INT, "truncated": _BOOL},
            ("lines", "truncated"),
        ),
        _get_logs,
    ),
    Tool(
        "get_trace",
        "Read an agent trace",
        f"Read one coding agent's trace (its messages, thinking, and tool calls), newest records "
        f"first (default {TRACE_DEFAULT_RECORDS}, at most {TRACE_MAX_RECORDS}; long fields are "
        "cut and the reply says so). agent_id comes from a factory's LIST_RUNNING_CLOUD_AGENTS "
        "or its log.",
        _obj(
            {
                "agent_id": _STR,
                "records": {"type": "integer", "minimum": 1, "maximum": TRACE_MAX_RECORDS, "default": TRACE_DEFAULT_RECORDS},
            },
            ("agent_id",),
        ),
        _out(
            {"agent_id": _STR, "path": _STR, "records": {"type": "array"}, "record_count": _INT, "total_records": _INT, "truncated": _BOOL},
            ("records", "truncated"),
        ),
        _get_trace,
    ),
    Tool(
        "supervisor_status",
        "Back-end process status",
        "List the running back-end processes (endpoint, the member each serves, pid, alive, "
        "uptime), the graph runners (graph, status, pid, alive, uptime, heartbeat age, "
        "member back-ends) and the Supervisor's state and lock. Use it when describe_graph "
        "says a back-end is not running.",
        _obj({}),
        _out(
            {
                "supervisor": {"type": "object"},
                "redis": _STR,
                "lock": {"type": "object"},
                "backends": {"type": "array"},
                "runners": {"type": "array"},
            },
            ("supervisor", "backends"),
        ),
        _supervisor_status,
    ),
)

BY_NAME = {tool.name: tool for tool in TOOLS}

__all__ = ["BY_NAME", "TOOLS", "Tool", "ToolResult", "quoted", "read_log", "read_trace"]
