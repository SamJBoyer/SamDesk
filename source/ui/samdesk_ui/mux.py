"""Cable multiplexer: one live pin out of a ring of two to four.

The body is a circle. Positions sit on it clockwise from the top, one pin
each, all inputs or all outputs. Clicking the body steps the selection and
cuts every cable on those pins through the canvas delete path. The selected
name is a graph parameter when the caller passes ``parameter``.

Dear PyGui calls in here run from the click handler, which the frame thread
delivers. Nothing in this module starts a thread.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Optional, Sequence

from samdesk_contracts.chrome import CHROME, HAIRLINE, scale_rgb
from samdesk_ui.cables import PIN_KINDS, add_pin, current_graph, pin_label_color
from samdesk_ui.zoom import scaled_size

# About one control row. IssueSelector/layout.png draws the ring the same
# height as the buttons beside it (a little over one row), not a column.
# Not a width token. The pins are node attributes.
MUX = 26
DOT_R = 2.2
RIM = 2.8
# Selection ring outside the live mark. A fixed 3px halo does not fit a
# one-row body.
_HALO = 0.45
_CLEAR = (0, 0, 0, 0)

# Shape follows the pin grammar in docs/policies/node-style.md.
# (shape, filled). Unknown kinds draw a filled circle.
_MARKS: dict[str, tuple[str, bool]] = {
    "signal": ("circle", True),
    "color": ("triangle", True),
    "gate": ("square", True),
    "work": ("circle", False),
    "why": ("circle", False),
    "work_order": ("circle", False),
    "task": ("circle", False),
    "model": ("square", False),
    "repo": ("square", False),
    "target": ("square", False),
    "command": ("square", False),
    "folder": ("triangle", False),
    "json": ("circle", False),
    "when": ("triangle", False),
}

_MUXES: dict[str, "_Mux"] = {}


def next_index(index: int, count: int) -> int:
    """One step clockwise. The last position wraps to the first."""
    count = int(count)
    if count <= 0:
        return 0
    return (int(index) + 1) % count


def selected_index(names: Sequence[str], selected: str) -> int:
    """Index of ``selected`` in ``names``, or 0 when the name is not there."""
    try:
        return list(names).index(selected)
    except ValueError:
        return 0


def selection_tooltip(name: str, kind: str) -> str:
    """Hover line: the live position, and that a click steps clockwise."""
    if name == kind:
        return f"{name} · click switches"
    return f"{name} · {kind} · click switches"


def slot_points(
    count: int,
    side: float,
    *,
    dot: float = DOT_R,
    rim: float = RIM,
    zoom: float = 1.0,
) -> list[tuple[float, float]]:
    """Centers of ``count`` marks, clockwise from the top of a ``side`` square.

    Index 0 is the top. For three positions the next two are bottom-right,
    then bottom-left.
    """
    count = int(count)
    if count <= 0:
        return []
    zoom = float(zoom) if zoom else 1.0
    dot_px = float(dot) * zoom
    rim_px = float(rim) * zoom
    center = float(side) / 2.0
    orbit = max(dot_px, center - dot_px - rim_px)
    points: list[tuple[float, float]] = []
    for index in range(count):
        theta = index * (2.0 * math.pi / count)
        points.append(
            (
                center + orbit * math.sin(theta),
                center - orbit * math.cos(theta),
            )
        )
    return points


def _positions(raw: Sequence[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    rows = tuple((str(name).strip(), str(kind).strip()) for name, kind in raw)
    if not 2 <= len(rows) <= 4:
        raise ValueError(
            f"a cable multiplexer needs 2 to 4 positions, got {len(rows)}"
        )
    names = [name for name, _kind in rows]
    if any(not name for name in names):
        raise ValueError("a cable multiplexer position needs a name")
    if len(set(names)) != len(names):
        raise ValueError("cable multiplexer position names must be unique")
    unknown = [kind for _name, kind in rows if kind not in PIN_KINDS]
    if unknown:
        raise ValueError(f"unknown cable kind {unknown[0]!r}")
    return rows


def _dim(color, amount: float = 0.38, alpha: int = 140):
    return scale_rgb(color, amount, alpha=alpha)


def dim_pin_theme(kind: str) -> str:
    """Shared dim pin theme for one cable kind. Recreated if the context died."""
    import dearpygui.dearpygui as dpg

    tag = f"samdesk::mux::dim::{kind}"
    if dpg.does_item_exist(tag):
        return tag
    base = pin_label_color(kind)
    color = _dim(base)
    hover = _dim(base, amount=0.55, alpha=180)
    with dpg.theme(tag=tag):
        with dpg.theme_component(dpg.mvAll):
            dpg.add_theme_color(
                dpg.mvNodeCol_Pin, color, category=dpg.mvThemeCat_Nodes
            )
            dpg.add_theme_color(
                dpg.mvNodeCol_PinHovered, hover, category=dpg.mvThemeCat_Nodes
            )
    return tag


def _mark(kind: str) -> tuple[str, bool]:
    return _MARKS.get(kind, ("circle", True))


def _triangle(x: float, y: float, radius: float):
    return (
        (x, y - radius),
        (x - radius * 0.866, y + radius * 0.5),
        (x + radius * 0.866, y + radius * 0.5),
    )


def _square(x: float, y: float, radius: float):
    half = radius * 0.85
    return (x - half, y - half), (x + half, y + half)


@dataclass
class _Mux:
    tag: str
    node_tag: str
    role: str
    node: str
    parameter: str
    positions: tuple[tuple[str, str], ...]
    index: int
    pin_tags: tuple[str, ...]
    draw_tag: str
    custom_tooltip: Optional[str] = None
    zoom: float = 1.0
    on_change: Optional[Callable[[str], None]] = None
    _clicking: bool = False

    def selected(self) -> tuple[str, str]:
        return self.positions[self.index]

    def tooltip_text(self) -> str:
        if self.custom_tooltip:
            return self.custom_tooltip
        name, kind = self.selected()
        return selection_tooltip(name, kind)

    def advance(self) -> str:
        """Step clockwise, cut cables on these pins, and repaint.

        A second delivery of the same click (group and drawlist) does not
        step again.
        """
        if self._clicking:
            return self.selected()[0]
        return self._move_to(next_index(self.index, len(self.positions)))

    def _move_to(self, index: int) -> str:
        """Cut cables on these pins, light ``index``, repaint, then tell the node."""
        self._clicking = True
        try:
            self._cut()
            self.index = int(index)
            self._apply_pins()
            self.paint(self.zoom)
            name = self.selected()[0]
        finally:
            self._clicking = False
        if self.on_change is not None:
            self.on_change(name)
        return name

    def _cut(self) -> None:
        bus = current_graph()
        cut = getattr(bus, "cut_cables_on", None)
        if callable(cut):
            cut(self.pin_tags)

    def _apply_pins(self) -> None:
        import dearpygui.dearpygui as dpg

        bus = current_graph()
        theme_for = getattr(bus, "pin_theme", None)
        for index, (pin, (name, kind)) in enumerate(zip(self.pin_tags, self.positions)):
            live = index == self.index
            if not dpg.does_item_exist(pin):
                continue
            meta = dict(dpg.get_item_user_data(pin) or {})
            meta["live"] = live
            meta.setdefault("name", name)
            meta.setdefault("kind", kind)
            meta.setdefault("role", self.role)
            meta.setdefault("node", self.node)
            dpg.set_item_user_data(pin, meta)
            if live and callable(theme_for):
                dpg.bind_item_theme(pin, theme_for(kind))
            elif not live:
                dpg.bind_item_theme(pin, dim_pin_theme(kind))
            label = f"{pin}::label"
            if dpg.does_item_exist(label):
                color = pin_label_color(kind)
                if not live:
                    color = _dim(color)
                dpg.configure_item(label, color=color)
        tip = f"{self.tag}::tip_text"
        if dpg.does_item_exist(tip):
            dpg.set_value(tip, self.tooltip_text())

    def paint(self, zoom: float) -> None:
        """Resize the body and redraw the ring. Safe after the widgets are gone."""
        import dearpygui.dearpygui as dpg

        self.zoom = float(zoom) if zoom else 1.0
        if not dpg.does_item_exist(self.draw_tag):
            return
        side = scaled_size(MUX, self.zoom)
        dpg.configure_item(self.draw_tag, width=side, height=side)
        dpg.delete_item(self.draw_tag, children_only=True)
        self._draw(side)

    def _draw(self, side: int) -> None:
        import dearpygui.dearpygui as dpg

        zoom = self.zoom
        center = side / 2.0
        stroke = max(1.0, 1.4 * zoom)
        radius = max(1.0, center - stroke)
        dpg.draw_circle(
            (center, center),
            radius,
            color=HAIRLINE,
            fill=CHROME,
            thickness=stroke,
            parent=self.draw_tag,
            tag=f"{self.tag}::rim",
        )
        points = slot_points(len(self.positions), side, zoom=zoom)
        dot = DOT_R * zoom
        for index, ((name, kind), (x, y)) in enumerate(zip(self.positions, points)):
            live = index == self.index
            color = pin_label_color(kind) if live else _dim(pin_label_color(kind))
            mark_r = dot if live else dot * 0.82
            if live:
                dpg.draw_circle(
                    (x, y),
                    mark_r + _HALO * DOT_R * zoom,
                    color=color,
                    fill=_CLEAR,
                    thickness=max(1.0, 1.2 * zoom),
                    parent=self.draw_tag,
                    tag=f"{self.tag}::ring::{name}",
                )
            shape, filled = _mark(kind)
            fill = color if filled else _CLEAR
            tag = f"{self.tag}::dot::{name}"
            if shape == "triangle":
                a, b, c = _triangle(x, y, mark_r)
                dpg.draw_triangle(
                    a, b, c, color=color, fill=fill, thickness=stroke, parent=self.draw_tag, tag=tag
                )
            elif shape == "square":
                pmin, pmax = _square(x, y, mark_r)
                dpg.draw_rectangle(
                    pmin, pmax, color=color, fill=fill, thickness=stroke, parent=self.draw_tag, tag=tag
                )
            else:
                dpg.draw_circle(
                    (x, y),
                    mark_r,
                    color=color,
                    fill=fill,
                    thickness=stroke,
                    parent=self.draw_tag,
                    tag=tag,
                )


def _on_body(_sender, _app_data, user_data) -> None:
    mux_click(str(user_data or ""))


def cable_mux(
    parent,
    tag: str,
    positions: Sequence[tuple[str, str]],
    *,
    role: str,
    node: str,
    selected: str = "",
    parameter: str = "",
    node_tag: str | None = None,
    scope=None,
    tooltip: str | None = None,
    on_change: Optional[Callable[[str], None]] = None,
) -> str:
    """Circular switch of 2–4 pins, all ``role`` (``in`` or ``out``).

    ``positions`` is ``(name, kind)`` pairs. ``kind`` is any cable kind.
    Only the selected position accepts a cable; the others are drawn dim.
    A click on the body steps clockwise and removes cables on these pins
    the same way deleting a cable on the canvas does.

    ``selected`` is the position name to light first (the first position
    when it is unknown). ``parameter``, when set, is the graph-parameter
    name :func:`mux_parameters` reports for the live position. ``tooltip``
    replaces the generated hover line.

    ``parent`` is the hosted node (``native_graph``). The circle and the
    pins are attributes of ``node_tag`` (default ``parent``). Returns the
    drawlist tag.
    """
    rows = _positions(positions)
    if role not in {"in", "out"}:
        raise ValueError(f"cable multiplexer role must be 'in' or 'out', got {role!r}")

    import dearpygui.dearpygui as dpg

    from samdesk_ui import layout

    host = str(node_tag or parent)
    names = [name for name, _kind in rows]
    index = selected_index(names, str(selected or "").strip())

    attr = f"{tag}::attr"
    hover = f"{tag}::hover"
    with dpg.node_attribute(
        parent=host, attribute_type=dpg.mvNode_Attr_Static, tag=attr
    ):
        dpg.bind_item_theme(attr, layout.node_body_theme())
        with dpg.group(parent=attr, tag=hover):
            dpg.add_drawlist(tag=tag, width=MUX, height=MUX, parent=hover)
    layout._record(scope, tag, MUX, MUX)

    pin_tags: list[str] = []
    for offset, (name, kind) in enumerate(rows):
        pin_tags.append(
            add_pin(
                host,
                name=name,
                role=role,
                kind=kind,
                node=node,
                caption=name,
                live=(offset == index),
            )
        )

    state = _Mux(
        tag=str(tag),
        node_tag=host,
        role=role,
        node=str(node),
        parameter=str(parameter or ""),
        positions=rows,
        index=index,
        pin_tags=tuple(pin_tags),
        draw_tag=str(tag),
        custom_tooltip=tooltip,
        on_change=on_change,
    )
    _MUXES[str(tag)] = state
    state._apply_pins()
    state.paint(1.0)

    tip = state.tooltip_text()
    with dpg.tooltip(parent=hover, tag=f"{tag}::tip"):
        dpg.add_text(tip, tag=f"{tag}::tip_text", wrap=layout.W_XL)

    handler = f"{tag}::handlers"
    if dpg.does_item_exist(handler):
        dpg.delete_item(handler)
    with dpg.item_handler_registry(tag=handler):
        dpg.add_item_clicked_handler(
            button=dpg.mvMouseButton_Left,
            callback=_on_body,
            user_data=str(tag),
        )
    dpg.bind_item_handler_registry(tag, handler)

    active = layout._scope(scope)
    if active is not None:
        active.record_painter(state.paint)
    return str(tag)


def set_mux_tooltip(tag: str, text: str) -> None:
    """Hover line for a multiplexer. Empty restores the generated line.

    A click still rewrites the tip from this text, so the line survives a step.
    """
    state = _MUXES.get(str(tag))
    if state is None:
        return
    state.custom_tooltip = str(text).strip() or None
    import dearpygui.dearpygui as dpg

    tip = f"{state.tag}::tip_text"
    if dpg.does_item_exist(tip):
        dpg.set_value(tip, state.tooltip_text())


def mux_click(tag: str) -> str:
    """What a click on the body does. Returns the newly selected name."""
    state = _MUXES.get(str(tag))
    if state is None:
        return ""
    return state.advance()


def mux_select(tag: str, name: str) -> bool:
    """Light the position ``name`` the way clicks would: its cables are cut first.

    For a node whose model changed the live position on its own (a restore,
    a design parameter). False when ``tag`` is gone, ``name`` is not a
    position, or it is already live.
    """
    state = _MUXES.get(str(tag))
    if state is None or state._clicking:
        return False
    names = [position for position, _kind in state.positions]
    if name not in names or names.index(name) == state.index:
        return False
    state._move_to(names.index(name))
    return True


def mux_selected(tag: str) -> tuple[str, str] | None:
    """``(name, kind)`` of the live position, or None when ``tag`` is gone."""
    state = _MUXES.get(str(tag))
    if state is None:
        return None
    return state.selected()


def mux_parameters(tag: str) -> dict[str, str]:
    """Graph parameter for the live position. Empty when none was declared."""
    state = _MUXES.get(str(tag))
    if state is None or not state.parameter:
        return {}
    name, _kind = state.selected()
    return {state.parameter: name}


def release(tag: str) -> None:
    """Drop bookkeeping and the click handler. The node delete removes widgets."""
    import dearpygui.dearpygui as dpg

    state = _MUXES.pop(str(tag), None)
    if state is None:
        return
    handler = f"{state.tag}::handlers"
    if dpg.does_item_exist(handler):
        dpg.delete_item(handler)


def forget_prefix(prefix: str) -> None:
    """Release multiplexers whose tag belongs to a deleted node."""
    text = str(prefix or "")
    if not text:
        return
    head = text if text.endswith("::") else f"{text}::"

    def owned(tag: str) -> bool:
        return tag == text or tag.startswith(head)

    for tag in [key for key in _MUXES if owned(key)]:
        release(tag)
