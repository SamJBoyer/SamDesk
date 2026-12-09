"""Harness fixture that hosts one cable multiplexer.

Not a catalog node: the operator palette does not list it. The test harness
and ``tools/scripts/node_preview.py`` register it so a graph can save and
load the live position. IssueSelector uses it for the output ring.
"""

from __future__ import annotations

from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import FeSpec, load_parameter_names, normalize_parameters
from samdesk_contracts.actions import PinSpec
from samdesk_ui import layout
from samdesk_ui.cables import current_graph
from samdesk_ui.mux import MUX

POSITIONS: tuple[tuple[str, str], ...] = (
    ("signal", "signal"),
    ("gate", "gate"),
    ("color", "color"),
)
PARAMETERS = load_parameter_names(__file__)
PARAM_SIDE = "SIDE"
PARAM_MUX = "MUX"

# Fallback box before the first layout. native_graph sizes to the widgets:
# the ring, then one row per position.
DEFAULT_WIDTH = MUX + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = (
    MUX
    + len(POSITIONS) * layout.ROW_H
    + len(POSITIONS) * layout.ITEM_SPACING[1]
    + 2 * layout.NODE_PADDING[1]
)

_ROLES: dict[str, str] = {}


def _role(value: str) -> str:
    return "in" if str(value or "").strip().lower() == "in" else "out"


def _pins(role: str) -> tuple[PinSpec, ...]:
    return tuple(
        PinSpec(
            name,
            kind,
            role,
            description=f"{name} {kind}",
        )
        for name, kind in POSITIONS
    )


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int,
    height: int,
    role: str,
    selected: str,
) -> None:
    _ = width, height
    _ROLES[tag_prefix] = role
    scope = layout.LayoutScope()
    with scope:
        layout.cable_mux(
            parent,
            f"{tag_prefix}::mux",
            POSITIONS,
            role=role,
            node="CableMux",
            node_tag=tag_prefix,
            selected=selected,
            parameter=PARAM_MUX,
            scope=scope,
            on_change=lambda name: _commit(tag_prefix, name),
        )
    bus = current_graph()
    if bus is not None:
        bus.attach(
            tag_prefix,
            apply_zoom=scope.apply_zoom,
            zoomable=scope.zoomable_items(),
        )

    def close() -> None:
        _ROLES.pop(tag_prefix, None)
        from samdesk_ui.mux import release

        release(f"{tag_prefix}::mux")
        live = current_graph()
        if live is not None:
            live.detach(tag_prefix)

    dpg.set_item_user_data(parent, close)


def _commit(tag_prefix: str, name: str) -> None:
    """Send the new live position to the viewed runner, which owns the graph file.

    CableMux has no model: its ``MUX`` parameter reaches the runner only as a
    ``set_parameters`` design command, as VisionBoard's commit points do.
    """
    from samdesk_contracts.runner import protocol as rp
    from samdesk_ui.cables import member_id_from_node
    from samdesk_ui.runner_view import current_link

    link = current_link()
    member_id = member_id_from_node(tag_prefix)
    if link is None or not member_id:
        return
    link.design(rp.design_set_parameters(link.graph, member_id, {PARAM_MUX: name}, sender="canvas"))


def read_parameters(tag_prefix: str) -> dict[str, str]:
    """SIDE and the live position name, for the graph file."""
    values = dict(layout.mux_parameters(f"{tag_prefix}::mux"))
    role = _ROLES.get(tag_prefix)
    if role:
        values[PARAM_SIDE] = role
    return values


def get_fe_spec(
    parameters: Optional[Mapping[str, str]] = None,
) -> FeSpec:
    values = normalize_parameters(parameters, PARAMETERS)
    role = _role(values.get(PARAM_SIDE, "out"))
    selected = values.get(PARAM_MUX, "")

    def build(parent: str, **kwargs: object) -> None:
        build_ui(
            parent,
            role=role,
            selected=selected,
            **kwargs,  # type: ignore[arg-type]
        )

    return FeSpec(
        name="CableMux",
        description="Cable mux. One live pin; click the ring to step clockwise.",
        icon=None,
        default_width=DEFAULT_WIDTH,
        default_height=DEFAULT_HEIGHT,
        build=build,
        parameters=PARAMETERS,
        read_parameters=read_parameters,
        native_graph=True,
        summary="Switches one live cable among signal, gate, and color.",
        pins=_pins(role),
    )


def install() -> None:
    """Register CableMux for graph load without adding it to the catalog."""
    from samdesk_canvas.board.samdesk_registry import register_extra_frontend

    register_extra_frontend("CableMux", get_fe_spec)


def preview_fixtures(state: str) -> dict | None:
    if state == "empty":
        return {"parameters": {PARAM_SIDE: "out", PARAM_MUX: "signal"}}
    if state == "one":
        return {"parameters": {PARAM_SIDE: "out", PARAM_MUX: "gate"}}
    return None
