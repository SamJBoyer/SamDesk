"""Typed graph cables: signal / color / gate / work / git.

The canvas host implements ``GraphBus``. Native-graph FEs (the Aether demo
nodes, and any later pin-bearing FE) read and write through ``current_graph()``.
The host must not import a node package by name to rewire a patch.

WORK pins are addressing, not a live value. Cabling a WORK source to a WORK
sink tells the source to publish on that sink's member id.

GIT pins carry a repo URL. A GIT source writes the URL; a GIT sink reads it
and treats that string as its ``GIT_URL``.
"""

from __future__ import annotations

from typing import Any, Callable, Optional, Protocol, runtime_checkable

PIN_KINDS = ("signal", "color", "gate", "work", "git")

# (src_node, src_pin, src_role, dst_node, dst_pin, dst_role)
DEMO_PATCH: tuple[tuple[str, str, str, str, str, str], ...] = (
    ("pulse", "signal", "out", "chroma", "signal", "in"),
    ("pulse", "gate", "out", "chroma", "flash", "in"),
    ("chroma", "color", "out", "stage", "color", "in"),
    ("pulse", "signal", "out", "stage", "signal", "in"),
    ("pulse", "gate", "out", "stage", "gate", "in"),
)

_PIN_SHAPES: dict[str, Any] = {
    "signal": None,
    "color": None,
    "gate": None,
    "work": None,
    "git": None,
}

_CURRENT: Optional["GraphBus"] = None

EvaluateFn = Callable[[float], None]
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
        _PIN_SHAPES["git"] = dpg.mvNode_PinShape_Quad
    return _PIN_SHAPES[kind]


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
    kind = src_meta.get("kind")
    return kind in PIN_KINDS and kind == dst_meta.get("kind")


def pin_meta(*, node: str, name: str, role: str, kind: str) -> dict[str, str]:
    return {"role": role, "kind": kind, "name": name, "node": node}


def member_id_from_node(node_tag: str) -> str:
    """``megadesk::{member_id}`` → member id. Bare ids pass through."""
    text = str(node_tag or "")
    prefix = "megadesk::"
    if text.startswith(prefix):
        return text[len(prefix) :].split("::", 1)[0]
    return text


def member_id_from_pin(pin: str) -> str:
    """``megadesk::{member_id}::work.in`` → member id."""
    parsed = split_pin_tag(pin)
    if parsed is not None:
        return parsed[0]
    text = str(pin or "")
    parts = text.split("::")
    if len(parts) >= 2 and parts[0] == "megadesk":
        return parts[1]
    return ""


def split_pin_tag(pin: str) -> tuple[str, str, str] | None:
    """``megadesk::{member_id}::{name}.{role}`` → ``(member_id, name, role)``."""
    text = str(pin or "")
    prefix = "megadesk::"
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
    node_tag: str, *, name: str, role: str, kind: str, node: str
) -> str:
    """Attach a typed pin to an already-built hosted node."""
    import dearpygui.dearpygui as dpg
    from megadesk_contracts.chrome import SIGNAL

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
    dpg.add_text(name, parent=tag, color=SIGNAL)
    return tag


def add_work_pin(node_tag: str, *, role: str, node: str) -> str:
    """Attach a WORK source (out) or sink (in) to an already-built hosted node."""
    return _add_kind_pin(node_tag, name="work", role=role, kind="work", node=node)


def add_git_pin(node_tag: str, *, role: str, node: str) -> str:
    """Attach a GIT source (out) or sink (in) to an already-built hosted node."""
    return _add_kind_pin(node_tag, name="git", role=role, kind="git", node=node)


def connected_work_sinks(source_node_tag: str) -> list[dict[str, str]]:
    """Sink member ids (and graphtype) currently cabled to this node's WORK out."""
    bus = current_graph()
    getter = getattr(bus, "work_sinks", None)
    if bus is None or not callable(getter):
        return []
    return list(getter(pin_tag(source_node_tag, "work", "out")))


def connected_git_url(sink_node_tag: str) -> str | None:
    """Cabled GIT URL into this node's ``git.in``, or ``None`` if unconnected."""
    bus = current_graph()
    pin = pin_tag(sink_node_tag, "git", "in")
    if bus is None or not bus.connected(pin):
        return None
    return str(bus.read(pin, "") or "").strip()


def apply_connected_git_url(sink_node_tag: str, widget: str) -> bool:
    """Copy a cabled GIT URL into ``widget``. Returns whether ``git.in`` is linked.

    While cabled the widget is locked so the GIT source owns the URL. Unlinking
    re-enables it and leaves the last value in place.
    """
    import dearpygui.dearpygui as dpg

    url = connected_git_url(sink_node_tag)
    cabled = url is not None
    if dpg.does_item_exist(widget):
        dpg.configure_item(widget, enabled=not cabled)
        if cabled and dpg.get_value(widget) != url:
            dpg.set_value(widget, url)
    return cabled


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


def current_graph() -> GraphBus | None:
    return _CURRENT


def bind_graph(bus: GraphBus | None) -> None:
    global _CURRENT
    _CURRENT = bus
