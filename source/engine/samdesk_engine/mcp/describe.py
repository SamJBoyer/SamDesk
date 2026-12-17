"""Plain-English description of a graph. Pure and deterministic: no model, no
Dear PyGui. The same graph always reads the same.

Input is the ``get_graph`` payload (members with their pins, summaries, and
states; cables). Members are grouped by the cables that join them, each group
in flow order, and every sentence uses the member's nickname.
"""

from __future__ import annotations

from pathlib import PurePath
from typing import Any, Mapping, Sequence

from samdesk_engine.mcp.arrange import topological_order

# What a cable into / out of a pin means, by cable kind. ``{who}`` is the
# member at the other end.
_INPUT = {
    "when": "runs whenever {who} fires",
    "gh": "works on the repo from {who}",
    "model": "uses the model from {who}",
    "work_order": "takes work orders from {who}",
    "why": "takes requests from {who}",
    "task": "takes tasks from {who}",
    "work": "takes work orders from {who}",
    "repo": "uses the repo from {who}",
    "target": "uses the target from {who}",
    "command": "uses the command from {who}",
    "json": "reads packets from {who}",
    "folder": "uses the folder from {who}",
}
_OUTPUT = {
    "when": "triggers {who}",
    "gh": "gives its repo to {who}",
    "model": "gives its model to {who}",
    "work_order": "sends the work order to {who}",
    "why": "sends the request to {who}",
    "task": "hands the task to {who}",
    "work": "hands the work order to {who}",
    "repo": "gives its repo to {who}",
    "target": "gives its target to {who}",
    "command": "gives its command to {who}",
    "json": "delivers packets to {who}",
    "folder": "gives its folder to {who}",
}
_VALUE_LIMIT = 80


def quoted(member: Mapping[str, Any]) -> str:
    """``‘Bug intake’ (IssueSelector)``, or just the node name when unlabeled."""
    node = str(member.get("node") or "")
    nickname = str(member.get("nickname") or "")
    if nickname and nickname != node:
        return f"‘{nickname}’ ({node})"
    return f"‘{node}’"


def _join(parts: Sequence[str]) -> str:
    parts = [p for p in parts if p]
    if len(parts) <= 1:
        return "".join(parts)
    if len(parts) == 2:
        return f"{parts[0]} and {parts[1]}"
    return ", ".join(parts[:-1]) + f", and {parts[-1]}"


def _components(ids: Sequence[str], edges: Sequence[tuple[str, str]]) -> list[list[str]]:
    """Members joined by cables, each group in the order given."""
    parent = {i: i for i in ids}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in edges:
        if a in parent and b in parent:
            parent[find(a)] = find(b)
    groups: dict[str, list[str]] = {}
    for i in ids:
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def _parameters(member: Mapping[str, Any]) -> str:
    shown = []
    for name, value in (member.get("parameters") or {}).items():
        text = " ".join(str(value).split())
        if not text:
            continue
        if len(text) > _VALUE_LIMIT:
            text = text[: _VALUE_LIMIT - 1] + "…"
        shown.append(f"{name}={text}")
    return f" Set: {', '.join(shown)}." if shown else ""


def needs_attention(graph: Mapping[str, Any]) -> list[str]:
    """What stands between this graph and running: one short line each."""
    members = list(graph.get("members") or [])
    cables = list(graph.get("cables") or [])
    seated = set()
    for cable in cables:
        seated.add((cable["src"]["member"], cable["src"]["pin"], "out"))
        seated.add((cable["dst"]["member"], cable["dst"]["pin"], "in"))
    lines: list[str] = []
    for member in members:
        who = quoted(member)
        if member.get("model") == "no_model":
            lines.append(f"{who} has no model in its graph runner yet, so it does not run there.")
            continue
        for pin in member.get("pins") or []:
            if not pin.get("required"):
                continue
            if (member["member_id"], pin["name"], pin["role"]) in seated:
                continue
            side = "input" if pin["role"] == "in" else "output"
            lines.append(f"{who}: required {pin['kind']} {side} '{pin['name']}' is not connected.")
        error = str(member.get("error") or "").strip()
        if error:
            lines.append(f"{who} reports an error: {error}")
        elif member.get("tone") == "failure" and member.get("status"):
            lines.append(f"{who} reports an error: {member['status']}")
        backend = member.get("backend") or {}
        state = str(backend.get("state") or "none")
        if state == "not running":
            lines.append(f"{who}: its back-end is not running.")
        elif state == "unknown":
            lines.append(
                f"{who}: its back-end state is unknown ({backend.get('detail') or 'Redis unreachable'})."
            )
    for name in graph.get("not_installed") or []:
        lines.append(f"A member uses node '{name}', which is not installed; it is kept in the file but does not run.")
    return lines


def describe(graph: Mapping[str, Any]) -> dict[str, Any]:
    """``{"text", "needs_attention", "order"}`` for a ``get_graph`` payload."""
    members = list(graph.get("members") or [])
    cables = list(graph.get("cables") or [])
    by_id = {m["member_id"]: m for m in members}
    # Reading order for ties: left to right, then top to bottom.
    ids = [
        m["member_id"]
        for m in sorted(
            members,
            key=lambda m: (
                float((m.get("position") or [0, 0])[0]),
                float((m.get("position") or [0, 0])[1]),
                str(m.get("nickname") or ""),
                m["member_id"],
            ),
        )
    ]
    edges = [
        (c["src"]["member"], c["dst"]["member"])
        for c in cables
        if c["src"]["member"] in by_id and c["dst"]["member"] in by_id
    ]
    name = str(graph.get("graph") or "") or PurePath(str(graph.get("path") or "graph")).stem
    head = (
        f"Graph ‘{name}’: {len(members)} node{'' if len(members) == 1 else 's'}, "
        f"{len(cables)} cable{'' if len(cables) == 1 else 's'}."
    )
    lines = [head]
    order: list[str] = []
    if not members:
        lines.append("The graph is empty. Call list_catalog, then add_node.")
    flows = [g for g in _components(ids, edges) if len(g) > 1]
    loose = [g[0] for g in _components(ids, edges) if len(g) == 1]
    for index, group in enumerate(flows, start=1):
        lines.append("")
        lines.append("Flow:" if len(flows) == 1 else f"Flow {index}:")
        for step, member_id in enumerate(topological_order(group, edges), start=1):
            order.append(member_id)
            lines.append(f"{step}. {_sentence(by_id[member_id], by_id, cables)}")
    if loose:
        lines.append("")
        lines.append("Not connected to anything:")
        for member_id in loose:
            order.append(member_id)
            lines.append(f"- {_sentence(by_id[member_id], by_id, cables)}")
    attention = needs_attention(graph)
    lines.append("")
    if attention:
        lines.append("Needs attention:")
        lines.extend(f"- {line}" for line in attention)
    else:
        lines.append("Needs attention: nothing.")
    return {"text": "\n".join(lines), "needs_attention": attention, "order": order}


def _sentence(
    member: Mapping[str, Any],
    by_id: Mapping[str, Mapping[str, Any]],
    cables: Sequence[Mapping[str, Any]],
) -> str:
    member_id = member["member_id"]
    summary = str(member.get("summary") or "").strip()
    if summary and summary[-1] not in ".!?":
        summary += "."
    text = quoted(member)
    text += f": {summary}" if summary else "."
    clauses: list[str] = []
    for cable in cables:
        if cable["dst"]["member"] == member_id and cable["src"]["member"] in by_id:
            phrase = _INPUT.get(str(cable.get("kind")), "is fed by {who}")
            clauses.append(phrase.format(who=quoted(by_id[cable["src"]["member"]])))
    for cable in cables:
        if cable["src"]["member"] == member_id and cable["dst"]["member"] in by_id:
            phrase = _OUTPUT.get(str(cable.get("kind")), "feeds {who}")
            clauses.append(phrase.format(who=quoted(by_id[cable["dst"]["member"]])))
    if clauses:
        text += f" It {_join(clauses)}."
    return text + _parameters(member)
