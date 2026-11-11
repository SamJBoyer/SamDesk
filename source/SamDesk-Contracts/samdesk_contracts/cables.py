"""Typed graph cables: signal / color / gate / work / why / whatwhy / where / model / git / folder / json / wildcard / poll.

The canvas host implements ``GraphBus``. Pin-bearing FEs read and write
through ``current_graph()``.
The host must not import a node package by name to rewire a patch.

WHATWHY, WHY, WHERE, and WORK pins are addressing, not a live value. Cabling
a source to a sink tells the source to publish on that sink's member id. The
sink accepts every cabled source. Each cable is a source that can publish a
contract there. Dragging that same pair again does not add a second cable.
WHATWHY carries the request and the target repo together. WHY remains so
older graphs still load; a saved WHY end seats on WHATWHY. WHERE names the
factory that will edit the files. WORK remains so older graphs still load.

MODEL pins carry a model string (the who), including parameter text such as
``effort=xhigh``. A MODEL source writes it; a MODEL sink reads it.

GIT pins carry a repo URL. A GIT source writes the URL; a GIT sink reads it
and uses that string as its repository. Sinks do not keep a URL field.

FOLDER pins carry the name of a folder grant (``notes``), never a path. A
FOLDER source writes the name; a sink resolves it on the computer it runs on
with ``connected_folder``. No cable carries a raw path, because one would let
any source point a sink anywhere (``docs/robots/ROBOTS.md``, Host secrets).

JSON pins carry one packet: ``event``, ``delivery``, and ``body``. The body
is the whole object. A source writes it with ``deliver_json``; that write is
the arrival, and every cabled sink is called with the packet. A sink reads
the latest packet with ``connected_json``. The packet is not saved on the
graph. WILDCARD and POLL stay empty taps.

WILDCARD and POLL pins are discrete events. Emitting on a source calls the
API method bound to every cabled sink. A sink accepts its own kind. A
WILDCARD source may also feed a POLL sink, so a wildcard pulse fires
``poll_remote``. A POLL source does not feed a WILDCARD sink. What the
method does downstream is arranged by the cables, not by the emitter.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Optional, Protocol, runtime_checkable

from samdesk_contracts.folders import FolderGrant, resolve_folder

PIN_KINDS = (
    "signal",
    "color",
    "gate",
    "work",
    "why",
    "whatwhy",
    "where",
    "model",
    "git",
    "folder",
    "json",
    "wildcard",
    "poll",
)

# Addressing cables name a sink. They do not carry a live value.
ADDRESSING_KINDS = frozenset({"work", "why", "whatwhy", "where"})

_PIN_SHAPES: dict[str, Any] = {
    "signal": None,
    "color": None,
    "gate": None,
    "work": None,
    "why": None,
    "whatwhy": None,
    "where": None,
    "model": None,
    "git": None,
    "folder": None,
    "json": None,
    "wildcard": None,
    "poll": None,
}

_CURRENT: Optional["GraphBus"] = None

EvaluateFn = Callable[[float], None]
WildcardFn = Callable[[], None]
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
        _PIN_SHAPES["whatwhy"] = dpg.mvNode_PinShape_Circle
        _PIN_SHAPES["where"] = dpg.mvNode_PinShape_Circle
        _PIN_SHAPES["model"] = dpg.mvNode_PinShape_Quad
        _PIN_SHAPES["git"] = dpg.mvNode_PinShape_Quad
        _PIN_SHAPES["folder"] = dpg.mvNode_PinShape_Triangle
        _PIN_SHAPES["json"] = dpg.mvNode_PinShape_Circle
        _PIN_SHAPES["wildcard"] = dpg.mvNode_PinShape_Triangle
        _PIN_SHAPES["poll"] = dpg.mvNode_PinShape_Circle
    return _PIN_SHAPES[kind]


def pin_label_color(kind: str):
    """Label color for a pin kind.

    WORK is the addressing accent (work, why, whatwhy, and where). MODEL and JSON
    reuse COLOR. Git and folder reuse SIGNAL. WILDCARD and POLL reuse GATE.
    """
    from samdesk_contracts.chrome import COLOR, GATE, SIGNAL, WILDCARD, WORK

    return {
        "signal": SIGNAL,
        "color": COLOR,
        "gate": GATE,
        "work": WORK,
        "why": WORK,
        "whatwhy": WORK,
        "where": WORK,
        "model": COLOR,
        "git": SIGNAL,
        "folder": SIGNAL,
        "json": COLOR,
        "wildcard": WILDCARD,
        "poll": WILDCARD,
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
    if src == dst:
        return True
    # A wildcard pulse is allowed to fire a poll sink.
    return src == "wildcard" and dst == "poll"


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
        dpg.add_text(text, parent=tag, color=pin_label_color(kind))
    else:
        dpg.add_spacer(width=1, height=1, parent=tag)
    return tag


def add_work_pin(
    node_tag: str, *, role: str, node: str, caption: str | None = None
) -> str:
    """Attach a WORK source (out) or sink (in) to an already-built hosted node."""
    return _add_kind_pin(
        node_tag, name="work", role=role, kind="work", node=node, caption=caption
    )


def add_why_pin(
    node_tag: str, *, role: str, node: str, caption: str | None = None
) -> str:
    """Attach a WHY source (out) or sink (in). Kept so older graphs still load."""
    return _add_kind_pin(
        node_tag, name="why", role=role, kind="why", node=node, caption=caption
    )


def add_whatwhy_pin(
    node_tag: str, *, role: str, node: str, caption: str | None = None
) -> str:
    """Attach a WHATWHY source (out) or sink (in).

    The request and the target repo travel on this one cable. The source
    already knows the repo from its own GIT sink.
    """
    return _add_kind_pin(
        node_tag,
        name="whatwhy",
        role=role,
        kind="whatwhy",
        node=node,
        caption=caption,
    )


def add_where_pin(
    node_tag: str,
    *,
    role: str,
    node: str,
    caption: str | None = None,
    name: str = "where",
) -> str:
    """Attach a WHERE source (out) or sink (in). The factory is the computer.

    ``name`` stays ``where`` for the usual single pin. A node with two WHERE
    outputs passes a different name for each; the kind is still ``where``.
    """
    return _add_kind_pin(
        node_tag,
        name=name or "where",
        role=role,
        kind="where",
        node=node,
        caption=caption,
    )


def add_model_pin(
    node_tag: str, *, role: str, node: str, caption: str | None = None
) -> str:
    """Attach a MODEL source (out) or sink (in). The value is the who string."""
    return _add_kind_pin(
        node_tag, name="model", role=role, kind="model", node=node, caption=caption
    )


def add_git_pin(
    node_tag: str, *, role: str, node: str, caption: str | None = None
) -> str:
    """Attach a GIT source (out) or sink (in) to an already-built hosted node."""
    return _add_kind_pin(
        node_tag, name="git", role=role, kind="git", node=node, caption=caption
    )


def add_folder_pin(
    node_tag: str, *, role: str, node: str, caption: str | None = None
) -> str:
    """Attach a FOLDER source (out) or sink (in) to an already-built hosted node."""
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
    """Attach a JSON source (out) or sink (in).

    A sink may bind ``on_packet``. The canvas calls it with the packet when a
    cabled source delivers. The packet is the whole delivery, not one field.
    """
    tag = _add_kind_pin(
        node_tag, name="json", role=role, kind="json", node=node, caption=caption
    )
    if role == "in" and on_packet is not None:
        bus = current_graph()
        bind = getattr(bus, "bind_json", None)
        if callable(bind):
            bind(tag, on_packet)
    return tag


def deliver_json(source_node_tag: str, packet: Mapping[str, Any]) -> None:
    """Write ``packet`` on this node's ``json.out`` and call every cabled sink."""
    bus = current_graph()
    deliver = getattr(bus, "deliver", None)
    if callable(deliver):
        deliver(pin_tag(source_node_tag, "json", "out"), packet)


def connected_json(sink_node_tag: str) -> dict[str, Any] | None:
    """Latest packet on this node's ``json.in``, or ``None`` when nothing is there."""
    bus = current_graph()
    pin = pin_tag(sink_node_tag, "json", "in")
    if bus is None or not bus.connected(pin):
        return None
    value = bus.read(pin, None)
    if not isinstance(value, dict):
        return None
    if not str(value.get("delivery") or "").strip():
        return None
    return value


def add_wildcard_pin(
    node_tag: str,
    *,
    role: str,
    node: str,
    on_pulse: WildcardFn | None = None,
    caption: str | None = None,
) -> str:
    """Attach a WILDCARD source (out) or sink (in).

    A sink may bind ``on_pulse``: the canvas calls that callable when a cabled
    source emits. Sources do not bind a method; they emit, and downstream
    sinks decide what runs.
    """
    tag = _add_kind_pin(
        node_tag,
        name="wildcard",
        role=role,
        kind="wildcard",
        node=node,
        caption=caption,
    )
    if role == "in" and on_pulse is not None:
        bus = current_graph()
        bind = getattr(bus, "bind_wildcard", None)
        if callable(bind):
            bind(tag, on_pulse)
    return tag


def emit_wildcard(source_node_tag: str) -> None:
    """Emit a WILDCARD pulse from this node's ``wildcard.out``."""
    bus = current_graph()
    emit = getattr(bus, "emit", None)
    if callable(emit):
        emit(pin_tag(source_node_tag, "wildcard", "out"))


def add_poll_pin(
    node_tag: str,
    *,
    role: str,
    node: str,
    on_pulse: WildcardFn | None = None,
    caption: str | None = None,
) -> str:
    """Attach a POLL source (out) or sink (in).

    A sink may bind ``on_pulse``. The canvas calls that callable when a cabled
    POLL source emits. WorkDispatcher and MergeManager bind this to poll the
    git remote. The caller owns the schedule.
    """
    tag = _add_kind_pin(
        node_tag,
        name="poll",
        role=role,
        kind="poll",
        node=node,
        caption=caption,
    )
    if role == "in" and on_pulse is not None:
        bus = current_graph()
        bind = getattr(bus, "bind_poll", None)
        if callable(bind):
            bind(tag, on_pulse)
    return tag


def emit_poll(source_node_tag: str) -> None:
    """Emit a POLL pulse from this node's ``poll.out``."""
    bus = current_graph()
    emit = getattr(bus, "emit", None)
    if callable(emit):
        emit(pin_tag(source_node_tag, "poll", "out"))


def connected_work_sinks(source_node_tag: str) -> list[dict[str, str]]:
    """Sink member ids (and graphtype) currently cabled to this node's WORK out."""
    return connected_addressed_sinks(source_node_tag, "work")


def connected_addressed_sinks(
    source_node_tag: str, pin_name: str
) -> list[dict[str, str]]:
    """Sink member ids cabled to this node's addressing out pin (``whatwhy``, ``where``, ``work``)."""
    bus = current_graph()
    if bus is None:
        return []
    pin = pin_tag(source_node_tag, pin_name, "out")
    getter = getattr(bus, "addressed_sinks", None)
    if not callable(getter):
        getter = getattr(bus, "work_sinks", None)
    if not callable(getter):
        return []
    return list(getter(pin))


def connected_model(sink_node_tag: str) -> str:
    """Cabled MODEL string into this node's ``model.in``, or ``""`` if unset."""
    bus = current_graph()
    pin = pin_tag(sink_node_tag, "model", "in")
    if bus is None or not bus.connected(pin):
        return ""
    return str(bus.read(pin, "") or "").strip()


def connected_git_url(sink_node_tag: str) -> str | None:
    """Cabled GIT URL into this node's ``git.in``, or ``None`` if unconnected."""
    bus = current_graph()
    pin = pin_tag(sink_node_tag, "git", "in")
    if bus is None or not bus.connected(pin):
        return None
    return str(bus.read(pin, "") or "").strip()


def connected_folder(sink_node_tag: str) -> FolderGrant | None:
    """The grant a cabled FOLDER source names into ``folder.in``, resolved here.

    ``None`` when the pin is unconnected or the source names no folder.
    Raises ``FolderNotGranted`` (it carries ``.name``) when this computer does
    not grant that name.
    """
    bus = current_graph()
    pin = pin_tag(sink_node_tag, "folder", "in")
    if bus is None or not bus.connected(pin):
        return None
    name = str(bus.read(pin, "") or "").strip()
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

    def bind_wildcard(self, pin: str, handler: WildcardFn) -> None: ...

    def bind_poll(self, pin: str, handler: WildcardFn) -> None: ...

    def bind_json(self, pin: str, handler: JsonFn) -> None: ...

    def emit(self, pin: str) -> None: ...

    def deliver(self, pin: str, packet: Mapping[str, Any]) -> None: ...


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
