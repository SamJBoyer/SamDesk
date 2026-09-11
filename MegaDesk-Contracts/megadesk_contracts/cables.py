"""Typed graph cables: signal / color / gate.

The canvas host implements ``GraphBus``. Native-graph FEs (the Aether demo
nodes, and any later pin-bearing FE) read and write through ``current_graph()``.
The host must not import a node package by name to rewire a patch.
"""

from __future__ import annotations

from typing import Any, Callable, Optional, Protocol, runtime_checkable

PIN_KINDS = ("signal", "color", "gate")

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
