"""Typed graph cables: signal / color / gate / work / why / whatwhy / where / model / gh / folder / json / when.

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

GH pins carry a repo URL. A GH source writes the URL; a GH sink reads it
and uses that string as its repository. Sinks do not keep a URL field.
A saved pin named ``git``, and a saved kind ``git``, seat on GH. New links
store kind ``gh``.

FOLDER pins carry the name of a folder grant (``notes``), never a path. A
FOLDER source writes the name; a sink resolves it on the computer it runs on
with ``connected_folder``. No cable carries a raw path, because one would let
any source point a sink anywhere (``docs/robots/ROBOTS.md``, Host secrets).

JSON pins carry one packet: ``event``, ``delivery``, and ``body``. The body
is the whole object. A source writes it with ``deliver_json``; that write is
the arrival, and every cabled sink is called with the packet. A sink reads
the latest packet with ``connected_json``. The packet is not saved on the
graph. WHEN stays an empty tap.

WHEN pins are discrete events. Emitting on a source calls the API method
bound to every cabled sink. A WHEN source feeds only a WHEN sink. What the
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
    "whatwhy",
    "where",
    "model",
    "gh",
    "folder",
    "json",
    "when",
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
    "gh": None,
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
        _PIN_SHAPES["whatwhy"] = dpg.mvNode_PinShape_Circle
        _PIN_SHAPES["where"] = dpg.mvNode_PinShape_Circle
        _PIN_SHAPES["model"] = dpg.mvNode_PinShape_Quad
        _PIN_SHAPES["gh"] = dpg.mvNode_PinShape_Quad
        _PIN_SHAPES["folder"] = dpg.mvNode_PinShape_Triangle
        _PIN_SHAPES["json"] = dpg.mvNode_PinShape_Circle
        _PIN_SHAPES["when"] = dpg.mvNode_PinShape_Triangle
    return _PIN_SHAPES[kind]


def pin_label_color(kind: str):
    """Label color for a pin kind.

    WORK is the addressing accent (work, why, whatwhy, and where). MODEL and JSON
    reuse COLOR. GH and folder reuse SIGNAL. WHEN reuses GATE.
    """
    from samdesk_contracts.chrome import COLOR, GATE, SIGNAL, WORK

    return {
        "signal": SIGNAL,
        "color": COLOR,
        "gate": GATE,
        "work": WORK,
        "why": WORK,
        "whatwhy": WORK,
        "where": WORK,
        "model": COLOR,
        "gh": SIGNAL,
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
    already knows the repo from its own GH sink.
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


def add_gh_pin(
    node_tag: str, *, role: str, node: str, caption: str | None = None
) -> str:
    """Attach a GH source (out) or sink (in) to an already-built hosted node."""
    return _add_kind_pin(
        node_tag, name="gh", role=role, kind="gh", node=node, caption=caption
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


def add_when_pin(
    node_tag: str,
    *,
    role: str,
    node: str,
    on_pulse: WhenFn | None = None,
    caption: str | None = None,
) -> str:
    """Attach a WHEN source (out) or sink (in).

    A sink may bind ``on_pulse``. The canvas calls that callable when a cabled
    WHEN source emits. The tap is empty: the sink decides what runs.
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


def emit_when(source_node_tag: str) -> None:
    """Emit a WHEN pulse from this node's ``when.out``."""
    bus = current_graph()
    emit = getattr(bus, "emit", None)
    if callable(emit):
        emit(pin_tag(source_node_tag, "when", "out"))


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


def connected_gh_url(sink_node_tag: str) -> str | None:
    """Cabled GH URL into this node's ``gh.in``, or ``None`` if unconnected."""
    bus = current_graph()
    pin = pin_tag(sink_node_tag, "gh", "in")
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

    def bind_when(self, pin: str, handler: WhenFn) -> None: ...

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


def dispatch_to_connected_sinks(
    redis: Any,
    source_node_tag: str,
    contract: Mapping[str, Any],
    *,
    pin: str = "whatwhy",
) -> list[str]:
    """Post one WORK hash per cabled sink and publish each Redis reference.

    Front-end only: it reads the live cable graph. The wire format and
    ``dispatch_work`` stay in ``samdesk_contracts.wire.work``.
    """
    sinks = connected_addressed_sinks(source_node_tag, pin)
    if not sinks:
        raise WorkUnrouted(f"no {pin.upper()} sink connected")
    source_id = member_id_from_node(source_node_tag)
    graph = current_graph_name()
    order_ids: list[str] = []
    missed: list[WorkUndelivered] = []
    for sink in sinks:
        payload = dict(contract)
        payload.setdefault("graphtype", sink.get("graphtype") or "")
        payload.setdefault("graph", graph)
        payload["source_id"] = source_id
        payload["order_id"] = new_order_id()
        try:
            order_ids.append(dispatch_work(redis, sink["sink_id"], payload))
        except WorkUndelivered as exc:
            # Keep going: one dead sink must not strand the others.
            missed.append(exc)
    if missed:
        first = missed[0]
        raise WorkUndelivered(
            f"{len(missed)} of {len(sinks)} {pin.upper()} sink(s) have no listener "
            f"({', '.join(m.sink_id for m in missed)})",
            order_id=first.order_id,
            sink_id=first.sink_id,
            delivered=order_ids,
        )
    return order_ids
