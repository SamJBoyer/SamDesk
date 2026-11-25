"""Typed graph cables: signal / color / gate / work / why / work_order / task / model / repo / target / command / folder / json / when.

The canvas host implements ``GraphBus``. Pin-bearing FEs read and write
through ``current_graph()``.
The host must not import a node package by name to rewire a patch.

Every cable except WHEN carries one flat ``dict[str, str]`` (``docs/policies/cable-value.md``).
The producer holds the current dict. A consumer reads it. WHEN carries nothing:
``emit_when`` calls each cabled input.

WORK_ORDER, WHY, TASK, and WORK pins are also that dict, and they still address
a Redis publish. Cabling an output to an input tells the output to publish on
that input's member id. The input accepts every cabled output. Each cable is an
output that can publish a contract there. Dragging that same pair again does not
add a second cable. WORK_ORDER is what IssueSelector and MergeResolver send to
TaskStage. Branch Selector holds the highlighted branch on TARGET and fires WHEN.
WHY remains so older graphs still load; a saved WHY end, and a saved WHATWHY end,
seat on WORK_ORDER. TASK is the package TaskStage sends to a factory and that
Switch routes. A saved WHERE end seats on TASK. WORK remains so older graphs still load.

REPO is ``{"repo_url": ...}``. TARGET is ``{"ref": ...}`` or ``{"issue": "123"}``.
COMMAND is ``{"instructions": ..., "title": ...}``. MODEL is ``{"model": ...}``.
FOLDER is ``{"name": ...}``, a grant name, never a path. JSON is the flat fields
of a pull request plus ``packet_path``. An empty dict means the producer has
nothing right now. ``None`` from a reader means the pin is unplugged. A saved
pin named ``git`` or ``gh``, and a saved kind ``git`` or ``gh``, seat on REPO.
New links store kind ``repo``. No node offers ``gh``.

FOLDER pins carry the name of a folder grant (``notes``), never a path. An
input resolves it on the computer it runs on
with ``connected_folder``. No cable carries a raw path, because one would let
any output point an input anywhere (``docs/robots/ROBOTS.md``, Host secrets).

JSON pins carry ``delivery``, ``action``, ``number``, ``title``, ``merged``, and
``packet_path`` (the full packet on disk). ``deliver_json`` writes that dict.
An input reads it with ``connected_json``. A consumer that must act once per
arrival dedupes on ``delivery``. WHEN stays an empty tap.

WHEN pins are discrete events. Emitting on an output calls the API method
bound to every cabled input. A WHEN output feeds only a WHEN input. What the
method does downstream is arranged by the cables, not by the emitter. A saved
pin named ``wildcard``, and a clock pin named ``poll``, seat on WHEN. New
links store kind ``when``.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Optional, Protocol, runtime_checkable

from samdesk_contracts.wire.work import (
    WorkUndelivered,
    WorkUnrouted,
    dispatch_work,
    new_order_id,
)
from samdesk_contracts.folders import FolderGrant, resolve_folder

PIN_KINDS = (
    "signal",
    "color",
    "gate",
    "work",
    "why",
    "work_order",
    "task",
    "model",
    "repo",
    "target",
    "command",
    "folder",
    "json",
    "when",
)

# Addressing cables name an input. They do not carry a live value.
ADDRESSING_KINDS = frozenset({"work", "why", "work_order", "task"})

_PIN_SHAPES: dict[str, Any] = {
    "signal": None,
    "color": None,
    "gate": None,
    "work": None,
    "why": None,
    "work_order": None,
    "task": None,
    "model": None,
    "repo": None,
    "target": None,
    "command": None,
    "folder": None,
    "json": None,
    "when": None,
}

_CURRENT: Optional["GraphBus"] = None

EvaluateFn = Callable[[float], None]
WhenFn = Callable[[], None]
JsonFn = Callable[[Mapping[str, Any]], None]
ZoomFn = Callable[[float], None]
Zoomable = list[tuple[str, float, float | None]]


def pin_tag(node_tag: str, name: str, role: str) -> str:
    """Stable DPG tag for a pin on a hosted node."""
    return f"{node_tag}::{name}.{role}"


def pin_shape(kind: str):
    """Dear PyGui pin shape for a cable kind. Circles / triangles / squares."""
    import dearpygui.dearpygui as dpg

    if _PIN_SHAPES["signal"] is None:
        _PIN_SHAPES["signal"] = dpg.mvNode_PinShape_CircleFilled
        _PIN_SHAPES["color"] = dpg.mvNode_PinShape_TriangleFilled
        _PIN_SHAPES["gate"] = dpg.mvNode_PinShape_QuadFilled
        _PIN_SHAPES["work"] = dpg.mvNode_PinShape_Circle
        _PIN_SHAPES["why"] = dpg.mvNode_PinShape_Circle
        _PIN_SHAPES["work_order"] = dpg.mvNode_PinShape_Circle
        _PIN_SHAPES["task"] = dpg.mvNode_PinShape_Circle
        _PIN_SHAPES["model"] = dpg.mvNode_PinShape_Quad
        _PIN_SHAPES["repo"] = dpg.mvNode_PinShape_Quad
        _PIN_SHAPES["target"] = dpg.mvNode_PinShape_Quad
        _PIN_SHAPES["command"] = dpg.mvNode_PinShape_Quad
        _PIN_SHAPES["folder"] = dpg.mvNode_PinShape_Triangle
        _PIN_SHAPES["json"] = dpg.mvNode_PinShape_Circle
        _PIN_SHAPES["when"] = dpg.mvNode_PinShape_Triangle
    return _PIN_SHAPES[kind]


def pin_label_color(kind: str):
    """Label color for a pin kind.

    WORK is the addressing accent (work, why, work_order, and task). MODEL and
    JSON reuse COLOR. Folder reuses SIGNAL. WHEN reuses GATE. REPO, TARGET,
    and COMMAND each have their own accent.
    """
    from samdesk_contracts.chrome import (
        COLOR,
        COMMAND,
        GATE,
        REPO,
        SIGNAL,
        TARGET,
        WORK,
    )

    return {
        "signal": SIGNAL,
        "color": COLOR,
        "gate": GATE,
        "work": WORK,
        "why": WORK,
        "work_order": WORK,
        "task": WORK,
        "model": COLOR,
        "repo": REPO,
        "target": TARGET,
        "command": COMMAND,
        "folder": SIGNAL,
        "json": COLOR,
        "when": GATE,
    }.get(kind, SIGNAL)


def orient_ends(
    a: Any,
    b: Any,
    meta_a: Optional[dict[str, Any]],
    meta_b: Optional[dict[str, Any]],
) -> Optional[tuple[Any, Any, dict[str, Any], dict[str, Any]]]:
    """Return (src, dst, src_meta, dst_meta) when one end is out and the other in."""
    if not meta_a or not meta_b:
        return None
    if meta_a.get("role") == "out" and meta_b.get("role") == "in":
        return a, b, dict(meta_a), dict(meta_b)
    if meta_a.get("role") == "in" and meta_b.get("role") == "out":
        return b, a, dict(meta_b), dict(meta_a)
    return None


def kinds_compatible(src_meta: dict[str, Any], dst_meta: dict[str, Any]) -> bool:
    src = src_meta.get("kind")
    dst = dst_meta.get("kind")
    if src not in PIN_KINDS or dst not in PIN_KINDS:
        return False
    return src == dst


def pin_meta(*, node: str, name: str, role: str, kind: str) -> dict[str, str]:
    return {"role": role, "kind": kind, "name": name, "node": node}


def member_id_from_node(node_tag: str) -> str:
    """``samdesk::{member_id}`` → member id. Bare ids pass through."""
    text = str(node_tag or "")
    prefix = "samdesk::"
    if text.startswith(prefix):
        return text[len(prefix) :].split("::", 1)[0]
    return text


def member_id_from_pin(pin: str) -> str:
    """``samdesk::{member_id}::work.in`` → member id."""
    parsed = split_pin_tag(pin)
    if parsed is not None:
        return parsed[0]
    text = str(pin or "")
    parts = text.split("::")
    if len(parts) >= 2 and parts[0] == "samdesk":
        return parts[1]
    return ""


def split_pin_tag(pin: str) -> tuple[str, str, str] | None:
    """``samdesk::{member_id}::{name}.{role}`` → ``(member_id, name, role)``."""
    text = str(pin or "")
    prefix = "samdesk::"
    if not text.startswith(prefix):
        return None
    rest = text[len(prefix) :]
    if "::" not in rest:
        return None
    member_id, tail = rest.split("::", 1)
    if not member_id or "." not in tail:
        return None
    name, role = tail.rsplit(".", 1)
    if not name or role not in {"in", "out"}:
        return None
    return member_id, name, role


def _add_kind_pin(
    node_tag: str,
    *,
    name: str,
    role: str,
    kind: str,
    node: str,
    caption: str | None = None,
) -> str:
    """Attach a typed pin to an already-built hosted node.

    ``caption`` defaults to ``name``. Pass ``""`` for an unlabeled pin.
    """
    import dearpygui.dearpygui as dpg

    tag = pin_tag(node_tag, name, role)
    if dpg.does_item_exist(tag):
        return tag
    attr_type = dpg.mvNode_Attr_Output if role == "out" else dpg.mvNode_Attr_Input
    dpg.add_node_attribute(
        parent=node_tag,
        tag=tag,
        attribute_type=attr_type,
        shape=pin_shape(kind),
        user_data=pin_meta(node=node, name=name, role=role, kind=kind),
    )
    bus = current_graph()
    if bus is not None:
        dpg.bind_item_theme(tag, bus.pin_theme(kind))
    text = name if caption is None else caption
    if text:
        dpg.add_text(
            text, parent=tag, tag=f"{tag}::label", color=pin_label_color(kind)
        )
    else:
        dpg.add_spacer(width=1, height=1, parent=tag)
    return tag


def pin_is_live(meta: Mapping[str, Any] | None) -> bool:
    """False when a multiplexer has parked this pin.

    Pins with no ``live`` flag are live. Only the cable multiplexer sets it.
    """
    if not isinstance(meta, Mapping) or "live" not in meta:
        return True
    return bool(meta["live"])


def add_pin(
    node_tag: str,
    *,
    name: str,
    role: str,
    kind: str,
    node: str,
    caption: str | None = None,
    live: bool = True,
) -> str:
    """Attach one typed pin. ``kind`` is any name in :data:`PIN_KINDS`.

    ``live`` is stored on the pin. A dead pin is still drawn; the canvas
    refuses a cable to it the same way it refuses a mismatched kind.
    """
    if role not in {"in", "out"}:
        raise ValueError(f"pin role must be 'in' or 'out', got {role!r}")
    if kind not in PIN_KINDS:
        raise ValueError(f"unknown cable kind {kind!r}")
    tag = _add_kind_pin(
        node_tag,
        name=name,
        role=role,
        kind=kind,
        node=node,
        caption=caption,
    )
    import dearpygui.dearpygui as dpg

    meta = dict(dpg.get_item_user_data(tag) or pin_meta(node=node, name=name, role=role, kind=kind))
    meta["live"] = bool(live)
    dpg.set_item_user_data(tag, meta)
    return tag


def add_work_pin(
    node_tag: str, *, role: str, node: str, caption: str | None = None
) -> str:
    """Attach a WORK output (out) or input (in) to an already-built hosted node."""
    return _add_kind_pin(
        node_tag, name="work", role=role, kind="work", node=node, caption=caption
    )


def add_why_pin(
    node_tag: str, *, role: str, node: str, caption: str | None = None
) -> str:
    """Attach a WHY output (out) or input (in). Kept so older graphs still load."""
    return _add_kind_pin(
        node_tag, name="why", role=role, kind="why", node=node, caption=caption
    )


def add_work_order_pin(
    node_tag: str, *, role: str, node: str, caption: str | None = None
) -> str:
    """Attach a WORK_ORDER output (out) or input (in).

    The cable names a REPO, a TARGET in that repo, and a COMMAND. The output
    already knows the repo from its own REPO input.
    """
    return _add_kind_pin(
        node_tag,
        name="work_order",
        role=role,
        kind="work_order",
        node=node,
        caption=caption,
    )


def add_task_pin(
    node_tag: str,
    *,
    role: str,
    node: str,
    caption: str | None = None,
    name: str = "task",
) -> str:
    """Attach a TASK output (out) or input (in). The factory is the computer.

    ``name`` stays ``task`` for the usual single pin. A node with two TASK
    outputs passes a different name for each; the kind is still ``task``.
    """
    return _add_kind_pin(
        node_tag,
        name=name or "task",
        role=role,
        kind="task",
        node=node,
        caption=caption,
    )


def add_repo_pin(
    node_tag: str, *, role: str, node: str, caption: str | None = None
) -> str:
    """Attach a REPO output (out) or input (in). The value is a repository URL."""
    return _add_kind_pin(
        node_tag, name="repo", role=role, kind="repo", node=node, caption=caption
    )


def add_target_pin(
    node_tag: str, *, role: str, node: str, caption: str | None = None
) -> str:
    """Attach a TARGET output (out) or input (in).

    The value is a branch name, or a git issue (``#123`` or the issue URL).
    """
    return _add_kind_pin(
        node_tag, name="target", role=role, kind="target", node=node, caption=caption
    )


def add_command_pin(
    node_tag: str, *, role: str, node: str, caption: str | None = None
) -> str:
    """Attach a COMMAND output (out) or input (in).

    The value is the prompt and context that transforms the target.
    """
    return _add_kind_pin(
        node_tag,
        name="command",
        role=role,
        kind="command",
        node=node,
        caption=caption,
    )


def add_model_pin(
    node_tag: str, *, role: str, node: str, caption: str | None = None
) -> str:
    """Attach a MODEL output (out) or input (in). The value is the who string."""
    return _add_kind_pin(
        node_tag, name="model", role=role, kind="model", node=node, caption=caption
    )


def add_folder_pin(
    node_tag: str, *, role: str, node: str, caption: str | None = None
) -> str:
    """Attach a FOLDER output (out) or input (in) to an already-built hosted node."""
    return _add_kind_pin(
        node_tag, name="folder", role=role, kind="folder", node=node, caption=caption
    )


def add_json_pin(
    node_tag: str,
    *,
    role: str,
    node: str,
    on_packet: JsonFn | None = None,
    caption: str | None = None,
) -> str:
    """Attach a JSON output (out) or input (in).

    The value is the flat pull-request dict. ``on_packet`` is ignored: a
    consumer reads ``connected_json`` when it paints, and dedupes on
    ``delivery``.
    """
    _ = on_packet
    return _add_kind_pin(
        node_tag, name="json", role=role, kind="json", node=node, caption=caption
    )


def deliver_json(output_node_tag: str, packet: Mapping[str, Any]) -> None:
    """Hold the flat fields of ``packet`` on this node's ``json.out``.

    A packet with no ``delivery`` is not stored. The full packet is written
    beside the ingress log, and ``packet_path`` points at that file.
    """
    from samdesk_contracts.json_cable import cable_value

    value = cable_value(packet)
    if value is None:
        return
    write_cable(output_node_tag, "json", value)


def connected_json(input_node_tag: str) -> dict[str, str] | None:
    """Latest JSON dict on ``json.in``, or ``None`` when that pin is unplugged."""
    return read_cable(input_node_tag, "json")


def add_when_pin(
    node_tag: str,
    *,
    role: str,
    node: str,
    on_pulse: WhenFn | None = None,
    caption: str | None = None,
) -> str:
    """Attach a WHEN output (out) or input (in).

    An input may bind ``on_pulse``. The canvas calls that callable when a cabled
    WHEN output emits. The tap is empty: the input decides what runs.
    """
    tag = _add_kind_pin(
        node_tag,
        name="when",
        role=role,
        kind="when",
        node=node,
        caption=caption,
    )
    if role == "in" and on_pulse is not None:
        bus = current_graph()
        bind = getattr(bus, "bind_when", None)
        if callable(bind):
            bind(tag, on_pulse)
    return tag


def emit_when(output_node_tag: str) -> None:
    """Emit a WHEN pulse from this node's ``when.out``."""
    bus = current_graph()
    emit = getattr(bus, "emit", None)
    if callable(emit):
        emit(pin_tag(output_node_tag, "when", "out"))


def connected_work_inputs(output_node_tag: str) -> list[dict[str, str]]:
    """Input member ids (and graphtype) currently cabled to this node's WORK out."""
    return connected_addressed_inputs(output_node_tag, "work")


def connected_addressed_inputs(
    output_node_tag: str, pin_name: str
) -> list[dict[str, str]]:
    """Input member ids cabled to this node's addressing out pin (``work_order``, ``task``, ``work``)."""
    bus = current_graph()
    if bus is None:
        return []
    pin = pin_tag(output_node_tag, pin_name, "out")
    getter = getattr(bus, "addressed_inputs", None)
    if not callable(getter):
        getter = getattr(bus, "work_inputs", None)
    if not callable(getter):
        return []
    return list(getter(pin))


def cable_field(seated: object, key: str) -> str:
    """One string from a DATA value.

    A dict is read at ``key``. A bare string is that string, so a test double
    that still returns the old cable text keeps working. ``None`` and a missing
    key are ``""``.
    """
    if isinstance(seated, dict):
        return str(seated.get(key) or "").strip()
    return str(seated or "").strip()


def write_cable(output_node_tag: str, name: str, value: Mapping[str, str]) -> None:
    """Hold ``value`` on ``name.out``. The bus refuses a value that is not flat strings."""
    bus = current_graph()
    if bus is None:
        return
    bus.write(pin_tag(output_node_tag, name, "out"), dict(value))


def read_cable(input_node_tag: str, name: str) -> dict[str, str] | None:
    """The dict on ``name.in``, or ``None`` when that pin is unplugged.

    An empty dict means the producer has nothing right now.
    """
    bus = current_graph()
    pin = pin_tag(input_node_tag, name, "in")
    if bus is None or not bus.connected(pin):
        return None
    value = bus.read(pin, None)
    if not isinstance(value, dict):
        return {}
    return {
        str(key): item
        for key, item in value.items()
        if isinstance(key, str) and isinstance(item, str)
    }


def connected_model(input_node_tag: str) -> dict[str, str] | None:
    """Cabled MODEL dict into ``model.in``, or ``None`` when unplugged."""
    return read_cable(input_node_tag, "model")


def connected_repo(input_node_tag: str) -> dict[str, str] | None:
    """Cabled REPO dict into ``repo.in``, or ``None`` when unplugged."""
    return read_cable(input_node_tag, "repo")


def broadcast_repo(output_node_tag: str, value: str) -> None:
    """Hold ``{"repo_url": value}`` on ``repo.out``. A blank URL is ``{}``."""
    text = str(value or "").strip()
    write_cable(output_node_tag, "repo", {"repo_url": text} if text else {})


def connected_target(input_node_tag: str) -> dict[str, str] | None:
    """Cabled TARGET dict into ``target.in``, or ``None`` when unplugged."""
    return read_cable(input_node_tag, "target")


def broadcast_target(output_node_tag: str, value: str) -> None:
    """Hold ``{"ref": value}`` on ``target.out``. A blank branch is ``{}``."""
    text = str(value or "").strip()
    write_cable(output_node_tag, "target", {"ref": text} if text else {})


def broadcast_issue(output_node_tag: str, number: str) -> None:
    """Hold ``{"issue": number}`` on ``target.out``. The number has no ``#``."""
    text = str(number or "").strip()
    if text.startswith("#") and text[1:].isdigit():
        text = text[1:]
    write_cable(output_node_tag, "target", {"issue": text} if text else {})


def connected_command(input_node_tag: str) -> dict[str, str] | None:
    """Cabled COMMAND dict into ``command.in``, or ``None`` when unplugged."""
    return read_cable(input_node_tag, "command")


def broadcast_command(output_node_tag: str, value: str, *, title: str = "") -> None:
    """Hold the prompt on ``command.out``. ``title`` defaults to the first line."""
    text = str(value or "").strip()
    payload: dict[str, str] = {}
    if text:
        payload["instructions"] = text
        head = str(title or "").strip()
        if not head:
            for line in text.splitlines():
                head = line.strip()
                if head:
                    break
        if head:
            payload["title"] = head
    write_cable(output_node_tag, "command", payload)


def connected_folder(input_node_tag: str) -> FolderGrant | None:
    """The grant a cabled FOLDER output names into ``folder.in``, resolved here.

    ``None`` when the pin is unconnected or the output names no folder.
    Raises ``FolderNotGranted`` (it carries ``.name``) when this computer does
    not grant that name.
    """
    seated = read_cable(input_node_tag, "folder")
    if seated is None:
        return None
    name = cable_field(seated, "name")
    if not name:
        return None
    return resolve_folder(name)


@runtime_checkable
class GraphBus(Protocol):
    """Live pin values and zoom, owned by the canvas host."""

    zoom: float
    clock: float

    def write(self, pin: str, value: Any) -> None: ...

    def read(self, dst: str, default: Any) -> Any: ...

    def connected(self, dst: str) -> bool: ...

    def attach(
        self,
        key: str,
        *,
        evaluate: EvaluateFn | None = None,
        apply_zoom: ZoomFn | None = None,
        zoomable: Zoomable | None = None,
    ) -> None: ...

    def detach(self, key: str) -> None: ...

    def pin_theme(self, kind: str) -> Any: ...

    def bind_when(self, pin: str, handler: WhenFn) -> None: ...

    def emit(self, pin: str) -> None: ...


def current_graph() -> GraphBus | None:
    return _CURRENT


def current_graph_name() -> str:
    """Name of the open graph file (its stem), or ``""`` when the host has none."""
    getter = getattr(current_graph(), "graph_name", None)
    if not callable(getter):
        return ""
    try:
        return str(getter() or "").strip()
    except Exception:  # noqa: BLE001 — a name is metadata; dispatch must go on
        return ""


def bind_graph(bus: GraphBus | None) -> None:
    global _CURRENT
    _CURRENT = bus


def dispatch_to_connected_inputs(
    redis: Any,
    output_node_tag: str,
    contract: Mapping[str, Any],
    *,
    pin: str = "work_order",
) -> list[str]:
    """Post one WORK hash per cabled input and publish each Redis reference.

    Front-end only: it reads the live cable graph. The wire format and
    ``dispatch_work`` stay in ``samdesk_contracts.wire.work``.
    """
    inputs = connected_addressed_inputs(output_node_tag, pin)
    if not inputs:
        raise WorkUnrouted(f"no {pin.upper()} input connected")
    output_id = member_id_from_node(output_node_tag)
    graph = current_graph_name()
    order_ids: list[str] = []
    missed: list[WorkUndelivered] = []
    for input in inputs:
        payload = dict(contract)
        payload.setdefault("graphtype", input.get("graphtype") or "")
        payload.setdefault("graph", graph)
        payload["output_id"] = output_id
        payload["order_id"] = new_order_id()
        try:
            order_ids.append(dispatch_work(redis, input["input_id"], payload))
        except WorkUndelivered as exc:
            # Keep going: one dead input must not strand the others.
            missed.append(exc)
    if missed:
        first = missed[0]
        raise WorkUndelivered(
            f"{len(missed)} of {len(inputs)} {pin.upper()} input(s) have no listener "
            f"({', '.join(m.input_id for m in missed)})",
            order_id=first.order_id,
            input_id=first.input_id,
            delivered=order_ids,
        )
    return order_ids
