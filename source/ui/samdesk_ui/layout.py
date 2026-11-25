"""Shared node layout kit: size tokens, one body theme, and zoom-aware builders.

Every size and spacing decision for a node front-end lives here so nodes stop
doing pixel arithmetic. Widths come from the token set in ``docs/policies/node-style.md``;
the only width math allowed is :func:`fit_width`, which sizes the single flex
cell of a :func:`list_row` from tokens (never from the panel width).

Builders take ``parent`` and ``tag``, return the tag, and record their base
size with the active :class:`LayoutScope` so a node's zoom hooks become::

``cable_mux`` is the circular pin switch (one live position, the rest dim).
It lives in :mod:`samdesk_ui.mux` and is re-exported here.

    def zoomable_items(self):
        return self._layout.zoomable_items()

Typical build::

    self._layout = LayoutScope()
    with self._layout, dpg.node_attribute(parent=node, ...) as attr:
        dpg.bind_item_theme(attr, layout.node_body_theme())
        layout.list_row(attr, tag("row"), [
            ("input", layout.FLEX, tag("url"), {"tooltip": "repo url"}),
            ("lamp", layout.LAMP, tag("lamp"), {"dot": tag("dot")}),
        ])
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Callable, Iterator, Mapping, Optional, Sequence

from samdesk_contracts.chrome import (
    BUTTON,
    CHROME,
    FRAME,
    HAIRLINE,
    MUTED,
    PAPER,
)
from samdesk_ui.zoom import floor_style, floored_size, scaled_size, snap_style

W_XS = 160
W_S = 170
W_M = 216
W_L = 220
W_XL = 320
ALLOWED_WIDTHS = frozenset({W_XS, W_S, W_M, W_L, W_XL})

ITEM_SPACING = (8, 5)
NODE_PADDING = (10, 8)
FRAME_PADDING = (4, 3)
ROUND_CONTROL = 4
ROUND_NODE = 7

# One 16px line inside FRAME_PADDING: the height of a button, combo, or input.
ROW_H = 16 + 2 * FRAME_PADDING[1]
LAMP = 16
LAMP_RADIUS = 6

# Width sentinel for the one cell of a list_row that takes the remaining width.
FLEX = "flex"

_BODY_THEME = "samdesk::layout::body_theme"
_THEME_ZOOM: list[tuple[Any, float, Optional[float]]] = []
_FLEX_TAGS: set[str] = set()
_WELL_INNER: dict[str, int] = {}
# Outer width of each well, so a row recorded on its own scope can still refit.
_WELL_OUTER: dict[str, int] = {}
_ACTIVE: list["LayoutScope"] = []

Cell = tuple  # (kind, width | FLEX, tag, {options})


def fit_width(*fixed: int, total: int = W_XL) -> int:
    """Width left for one flex cell beside ``fixed`` cells, never negative."""
    gaps = ITEM_SPACING[0] * len(fixed)
    return max(0, int(total) - sum(int(w) for w in fixed) - gaps)


def well_height(rows: int, row_h: int = ROW_H) -> int:
    """Outer height of a list_well that shows exactly ``rows`` rows."""
    rows = max(1, int(rows))
    return rows * row_h + (rows - 1) * ITEM_SPACING[1] + 2 * FRAME_PADDING[1]


def well_inner_width(outer: int = W_XL) -> int:
    """Width a row can use inside a list_well.

    The well's theme pads both sides by ``FRAME_PADDING``. A row as wide as
    the well's outer width scrolls sideways.
    """
    return max(0, int(outer) - 2 * FRAME_PADDING[0])


# Canvas node text is a 16px face, floored, never drawn under 6px
# (``samdesk_canvas.board.fonts.node_font_tag``). ``floor(16 × 0.4)`` is 6. An 8px floor
# made stacked nodes collide on the zoomed-out board. The row is that face
# plus two floored frame pads, which is never taller than ``22 × zoom``.
_NODE_FONT = 16
_NODE_FONT_MIN = 6


def scaled_control_height(zoom: float) -> int:
    """Height of a text control once the node font and frame padding floor."""
    font = max(_NODE_FONT_MIN, floored_size(_NODE_FONT, zoom))
    pad_y = int(floor_style(FRAME_PADDING[1] * float(zoom)))
    return font + 2 * pad_y


def fitted_row_height(zoom: float, row_h: int = ROW_H) -> int:
    """Row height after zoom. The default row is the floored text control.

    ``floor(16z) + 2·floor(3z)`` cannot exceed ``22z``. Other row heights
    floor on their own. The old ``max(round(22z), control)`` biased every
    row upward, and a tall node multiplied that error.
    """
    if int(row_h) == ROW_H:
        return scaled_control_height(zoom)
    return floored_size(row_h, zoom)


def fitted_well_height(rows: int, zoom: float, row_h: int = ROW_H) -> int:
    """Outer well height that holds ``rows`` rows at ``zoom`` without scrolling."""
    rows = max(1, int(rows))
    pad_y = int(floor_style(FRAME_PADDING[1] * float(zoom)))
    gap = int(floor_style(ITEM_SPACING[1] * float(zoom)))
    body = rows * fitted_row_height(zoom, row_h) + (rows - 1) * gap
    return body + 2 * pad_y


def fitted_flex_width(fixed: Sequence[int], outer: int, zoom: float) -> int:
    """Flex width that fills a well's padded interior after sizes snap.

    Scaling each cell and the padding on its own can make the row wider than
    the well. The flex cell gives that pixel back.
    """
    pad_x = int(snap_style(FRAME_PADDING[0] * float(zoom), FRAME_PADDING[0]))
    gap = int(snap_style(ITEM_SPACING[0] * float(zoom), ITEM_SPACING[0]))
    available = scaled_size(outer, zoom) - 2 * pad_x
    used = sum(scaled_size(int(w), zoom) for w in fixed) + gap * len(fixed)
    return max(0, available - used)


def is_flex(tag: Any) -> bool:
    return str(tag) in _FLEX_TAGS


def label_control_width(text_px: float) -> int:
    """Width of a control that shows ``text_px`` of label without clipping.

    Frame padding sits inside the control. Two extra pixels keep the last
    glyph off the rounded corner. A short word stays a short control: the
    160px token is several times "tap" or "trigger".
    """
    raw = float(text_px) + 2 * FRAME_PADDING[0] + 2
    width = int(raw)
    if width < raw:
        width += 1
    return max(1, width)


def first_existing_font(*tags: str) -> Optional[str]:
    """First of ``tags`` that is a live font, or None."""
    import dearpygui.dearpygui as dpg

    for tag in tags:
        try:
            if tag and dpg.does_item_exist(tag):
                return tag
        except Exception:
            continue
    return None


def _text_px(text: str, font: Optional[str]) -> float:
    """Advance width of ``text``. A missing font estimates a full word, not one glyph."""
    import dearpygui.dearpygui as dpg

    size = None
    try:
        if font and dpg.does_item_exist(font):
            size = dpg.get_text_size(text, font=font)
        else:
            size = dpg.get_text_size(text)
    except Exception:
        size = None
    if size and float(size[0]) >= 1.0:
        return float(size[0])
    return float(len(text)) * 9.0


def measure_text_width(text: str, *, font: Optional[str] = None) -> int:
    """Pixel advance of ``text`` in ``font`` (the body face when ``font`` is omitted)."""
    return max(1, int(_text_px(text, font) + 0.999))


def measure_label_width(text: str, *, font: Optional[str] = None) -> int:
    """Control width that shows ``text`` in full, including frame padding."""
    return label_control_width(_text_px(text, font))


def snug_face_width(labels: Sequence[str], *, title: str, caption: str) -> int:
    """Width of a one-word face.

    The node has to keep the face words, the title, and the caption whole.
    The width is the longest of those, not the 160px token.
    """
    body = first_existing_font("font_node_16", "font_body")
    title_font = first_existing_font("font_title") or body
    word = max(measure_label_width(label, font=body) for label in labels)
    return max(
        word,
        measure_text_width(title, font=title_font),
        measure_text_width(caption, font=body),
    )


# Controls sized by :func:`snug_face_width`. They are not width tokens.
_LABEL_WIDTHS: set[str] = set()


def mark_label_width(tag: str) -> None:
    """``tag`` is as wide as its label. The layout check does not demand a token."""
    _LABEL_WIDTHS.add(str(tag))


def is_label_width(tag: Any) -> bool:
    return str(tag) in _LABEL_WIDTHS


def forget_prefix(prefix: str) -> None:
    """Drop zoom-map entries for a deleted node.

    Widget tags are ``{node tag}`` or ``{node tag}::…``. Anything else stays,
    including another node's tags that merely share a prefix substring.
    """
    text = str(prefix or "")
    if not text:
        return
    head = text if text.endswith("::") else f"{text}::"

    def owned(tag: str) -> bool:
        return tag == text or tag.startswith(head)

    for tag in [item for item in _FLEX_TAGS if owned(item)]:
        _FLEX_TAGS.discard(tag)
    for tag in [item for item in list(_WELL_INNER) if owned(item)]:
        _WELL_INNER.pop(tag, None)
    for tag in [item for item in list(_WELL_OUTER) if owned(item)]:
        _WELL_OUTER.pop(tag, None)
    for tag in [item for item in _LABEL_WIDTHS if owned(item)]:
        _LABEL_WIDTHS.discard(tag)
    from samdesk_ui.scroll_box import forget_prefix as forget_scroll_boxes
    from samdesk_ui.mux import forget_prefix as forget_muxes

    forget_scroll_boxes(text)
    forget_muxes(text)


class LayoutScope:
    """Records every ``(tag, base_w, base_h)`` the builders create for one node.

    Use it as a context manager while building so module-level builders
    register into it, or pass ``scope=`` explicitly.
    """

    def __init__(self) -> None:
        self._items: list[tuple[str, float, Optional[float]]] = []
        self._lamps: list[tuple[str, float, float, float]] = []
        # tag, outer width, rows, row height — refit after zoom snapping.
        self._wells: list[tuple[str, int, int, int]] = []
        # flex tag, fixed cell widths, well tag.
        self._flex_rows: list[tuple[str, tuple[int, ...], str]] = []
        # Custom drawings (the cable multiplexer) repaint after sizes snap.
        self._painters: list[Callable[[float], None]] = []

    def __enter__(self) -> "LayoutScope":
        _ACTIVE.append(self)
        return self

    def __exit__(self, *_exc: object) -> None:
        if _ACTIVE and _ACTIVE[-1] is self:
            _ACTIVE.pop()
        elif self in _ACTIVE:
            _ACTIVE.remove(self)

    def record(self, tag: str, base_w: float, base_h: Optional[float] = None) -> str:
        self._items.append((str(tag), float(base_w), None if base_h is None else float(base_h)))
        return str(tag)

    def record_lamp(
        self,
        dot_tag: str,
        radius: float = LAMP_RADIUS,
        *,
        width: float = LAMP,
        height: float = ROW_H,
    ) -> str:
        self._lamps.append((str(dot_tag), float(radius), float(width), float(height)))
        return str(dot_tag)

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return list(self._items)

    def record_painter(self, paint: Callable[[float], None]) -> None:
        """``paint(zoom)`` runs at the end of :meth:`apply_zoom`.

        Drawings do not scale with the widget box. The cable multiplexer
        redraws its ring here so the marks stay on the circle.
        """
        self._painters.append(paint)

    def apply_zoom(self, zoom: float) -> None:
        """Scale every recorded size, lamp dot, and the shared body theme.

        Wells are then fitted again: independent rounding of padding, row
        height, and cell widths would otherwise open a scrollbar.
        """
        import dearpygui.dearpygui as dpg

        for tag, base_w, base_h in self._items:
            if not dpg.does_item_exist(tag):
                continue
            kwargs: dict[str, int] = {"width": scaled_size(base_w, zoom)}
            if base_h is not None:
                kwargs["height"] = _box_height(base_h, zoom)
            dpg.configure_item(tag, **kwargs)
        for dot, radius, width, height in self._lamps:
            if dpg.does_item_exist(dot):
                box_h = _box_height(height, zoom)
                dpg.configure_item(
                    dot,
                    center=(scaled_size(width, zoom) / 2.0, box_h / 2.0),
                    radius=max(1.0, radius * zoom),
                )
        wells = {tag: (outer, rows, row_h) for tag, outer, rows, row_h in self._wells}
        for tag, _outer, rows, row_h in self._wells:
            if dpg.does_item_exist(tag):
                dpg.configure_item(tag, height=fitted_well_height(rows, zoom, row_h))
        for flex_tag, fixed, well_tag in self._flex_rows:
            info = wells.get(well_tag)
            outer = info[0] if info is not None else _WELL_OUTER.get(well_tag)
            if outer is None or not dpg.does_item_exist(flex_tag):
                continue
            dpg.configure_item(
                flex_tag, width=fitted_flex_width(fixed, outer, zoom)
            )
        for paint in self._painters:
            paint(zoom)
        apply_theme_zoom(zoom)

    def release(self) -> None:
        """Drop this scope's zoom-map entries. Deleted rows and nodes call this.

        ``_FLEX_TAGS``, ``_WELL_INNER``, and ``_WELL_OUTER`` are process-wide
        so a row can refit a well built by another scope. They do not notice
        when Dear PyGui deletes the widgets.
        """
        for tag, _base_w, _base_h in self._items:
            _FLEX_TAGS.discard(tag)
        for flex_tag, _fixed, _well in self._flex_rows:
            _FLEX_TAGS.discard(flex_tag)
        for tag, _outer, _rows, _row_h in self._wells:
            _WELL_INNER.pop(tag, None)
            _WELL_OUTER.pop(tag, None)
        self._flex_rows.clear()
        self._wells.clear()


def _box_height(base_h: float, zoom: float) -> int:
    """Pixel height for a recorded widget. ``ROW_H`` tracks text controls.

    Every other height floors. Widths stay on ``scaled_size`` (round).
    """
    if int(base_h) == ROW_H:
        return fitted_row_height(zoom, ROW_H)
    return floored_size(base_h, zoom)


def _scope(scope: Optional[LayoutScope]) -> Optional[LayoutScope]:
    if scope is not None:
        return scope
    return _ACTIVE[-1] if _ACTIVE else None


def _record(scope: Optional[LayoutScope], tag: str, w: float, h: Optional[float] = None) -> None:
    active = _scope(scope)
    if active is not None:
        active.record(tag, w, h)


def _zoom_style(target: Any, x: float, y: Optional[float] = None) -> None:
    import dearpygui.dearpygui as dpg

    if y is None:
        item = dpg.add_theme_style(target, x)
    else:
        item = dpg.add_theme_style(target, x, y)
    _THEME_ZOOM.append((item, float(x), None if y is None else float(y)))


def node_body_theme() -> str:
    """The one Dear PyGui theme for node bodies: spacing, padding, rounding, colors."""
    import dearpygui.dearpygui as dpg

    if dpg.does_item_exist(_BODY_THEME):
        return _BODY_THEME
    _THEME_ZOOM.clear()
    with dpg.theme(tag=_BODY_THEME):
        with dpg.theme_component(dpg.mvAll):
            dpg.add_theme_color(dpg.mvThemeCol_Text, PAPER)
            dpg.add_theme_color(dpg.mvThemeCol_TextDisabled, MUTED)
            dpg.add_theme_color(dpg.mvThemeCol_FrameBg, FRAME)
            dpg.add_theme_color(dpg.mvThemeCol_Button, BUTTON)
            dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, (44, 62, 84, 255))
            dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, (20, 140, 160, 255))
            dpg.add_theme_color(dpg.mvThemeCol_ChildBg, CHROME)
            dpg.add_theme_color(dpg.mvThemeCol_Border, HAIRLINE)
            dpg.add_theme_style(dpg.mvStyleVar_ChildBorderSize, 1)
            _zoom_style(dpg.mvStyleVar_ItemSpacing, *ITEM_SPACING)
            _zoom_style(dpg.mvStyleVar_FramePadding, *FRAME_PADDING)
            _zoom_style(dpg.mvStyleVar_WindowPadding, *FRAME_PADDING)
            _zoom_style(dpg.mvStyleVar_FrameRounding, ROUND_CONTROL)
            _zoom_style(dpg.mvStyleVar_ChildRounding, ROUND_CONTROL)
    return _BODY_THEME


def apply_theme_zoom(zoom: float) -> None:
    import dearpygui.dearpygui as dpg

    # The style ids belong to one Dear PyGui context. After that context is
    # destroyed the integers get handed out again, and writing frame padding
    # onto them overwrites whatever new widget reused the id.
    if not dpg.does_item_exist(_BODY_THEME):
        _THEME_ZOOM.clear()
        return
    for item, x, y in _THEME_ZOOM:
        if not dpg.does_item_exist(item):
            continue
        sx = snap_style(x * zoom, x)
        sy = sx if y is None else floor_style(y * zoom)
        dpg.set_value(item, [sx, sy])


def tooltip(tag: str, text: str) -> str:
    """Hover explanation for ``tag``. UI text never explains itself; this does."""
    return _attach_tooltip(tag, text)


def set_tooltip(tag: str, text: str) -> str:
    """Replace the hover line on ``tag``. Creates it when it is missing."""
    import dearpygui.dearpygui as dpg

    tip = f"{tag}::tip"
    text_tag = f"{tip}_text"
    if dpg.does_item_exist(text_tag):
        dpg.set_value(text_tag, text)
        return tip
    if dpg.does_item_exist(tip):
        for child in dpg.get_item_children(tip, 1) or []:
            try:
                kind = str(dpg.get_item_type(child))
            except Exception:
                continue
            if kind.endswith("mvText"):
                dpg.set_value(child, text)
                return tip
        dpg.delete_item(tip)
    if not dpg.does_item_exist(tag):
        return tip
    with dpg.tooltip(parent=tag, tag=tip):
        dpg.add_text(text, wrap=W_XL, tag=text_tag)
    return tip


def _attach_tooltip(tag: str, text: str) -> str:
    import dearpygui.dearpygui as dpg

    tip = f"{tag}::tip"
    with dpg.tooltip(parent=tag, tag=tip):
        dpg.add_text(text, wrap=W_XL, tag=f"{tip}_text")
    return tip


def status_line(
    parent: Any,
    tag: str,
    text: str = "",
    *,
    color=MUTED,
    tooltip: Optional[str] = None,
    show: bool = True,
) -> str:
    """One muted line of text.

    ``show=False`` keeps the value for tests and the face reader, and does
    not draw it. The lamp, or a multiplexer tooltip, carries the words.
    """
    import dearpygui.dearpygui as dpg

    dpg.add_text(text, parent=parent, tag=tag, color=color, show=show)
    if tooltip:
        _attach_tooltip(tag, tooltip)
    return tag


@contextmanager
def row(parent: Any, tag: str) -> Iterator[str]:
    """Horizontal group with standard item spacing."""
    import dearpygui.dearpygui as dpg

    with dpg.group(parent=parent, tag=tag, horizontal=True):
        yield tag


def button(
    parent: Any,
    tag: str,
    label: str,
    width: int = W_S,
    *,
    tooltip: Optional[str] = None,
    callback: Optional[Callable] = None,
    user_data: Any = None,
    scope: Optional[LayoutScope] = None,
) -> str:
    import dearpygui.dearpygui as dpg

    dpg.add_button(
        parent=parent,
        tag=tag,
        label=label,
        width=width,
        height=ROW_H,
        callback=callback,
        user_data=user_data,
    )
    _record(scope, tag, width, ROW_H)
    if tooltip:
        _attach_tooltip(tag, tooltip)
    return tag


def combo(
    parent: Any,
    tag: str,
    items: Sequence[str],
    width: int = W_S,
    *,
    tooltip: Optional[str] = None,
    default_value: str = "",
    callback: Optional[Callable] = None,
    scope: Optional[LayoutScope] = None,
) -> str:
    import dearpygui.dearpygui as dpg

    dpg.add_combo(
        list(items),
        parent=parent,
        tag=tag,
        width=width,
        default_value=default_value,
        callback=callback,
    )
    _record(scope, tag, width)
    # The open list is an ImGui popup. Register it so the wheel scrolls the
    # list instead of zooming the canvas. See samdesk_ui.scroll_box.
    from samdesk_ui.scroll_box import register_combo

    register_combo(tag)
    if tooltip:
        _attach_tooltip(tag, tooltip)
    return tag


def text_input(
    parent: Any,
    tag: str,
    width: int = W_S,
    *,
    tooltip: Optional[str] = None,
    scope: Optional[LayoutScope] = None,
    **kwargs: Any,
) -> str:
    """Single-line input. ``kwargs`` pass through (``default_value``, ``hint``, …)."""
    import dearpygui.dearpygui as dpg

    dpg.add_input_text(parent=parent, tag=tag, width=width, **kwargs)
    _record(scope, tag, width)
    if tooltip:
        _attach_tooltip(tag, tooltip)
    return tag


def int_input(
    parent: Any,
    tag: str,
    width: int = W_S,
    *,
    tooltip: Optional[str] = None,
    scope: Optional[LayoutScope] = None,
    **kwargs: Any,
) -> str:
    """Integer input with +/- steps. ``kwargs`` pass through (``min_value``, …)."""
    import dearpygui.dearpygui as dpg

    dpg.add_input_int(parent=parent, tag=tag, width=width, **kwargs)
    _record(scope, tag, width)
    if tooltip:
        _attach_tooltip(tag, tooltip)
    return tag


def spacer(
    parent: Any,
    tag: str,
    width: int = LAMP,
    *,
    scope: Optional[LayoutScope] = None,
) -> str:
    """Empty width. Lines a flex field up with the row above it."""
    import dearpygui.dearpygui as dpg

    dpg.add_spacer(parent=parent, tag=tag, width=width, height=ROW_H)
    _record(scope, tag, width, ROW_H)
    return tag


def lamp(
    parent: Any,
    tag: str,
    dot: str,
    color=MUTED,
    *,
    tooltip: Optional[str] = None,
    scope: Optional[LayoutScope] = None,
) -> str:
    """A LAMP-sized status light. ``dot`` is the circle tag nodes recolor."""
    import dearpygui.dearpygui as dpg

    # The dot stays LAMP wide, but the drawlist is a full row tall so the
    # light sits on the same center line as buttons and inputs.
    # Drawlists cannot own a tooltip; the wrapping group carries it.
    hover = f"{tag}::hover"
    center = (LAMP / 2.0, ROW_H / 2.0)
    with dpg.group(parent=parent, tag=hover):
        with dpg.drawlist(tag=tag, width=LAMP, height=ROW_H):
            dpg.draw_circle(center, LAMP_RADIUS, fill=color, color=color, tag=dot)
    _record(scope, tag, LAMP, ROW_H)
    active = _scope(scope)
    if active is not None:
        active.record_lamp(dot, width=LAMP, height=ROW_H)
    if tooltip:
        _attach_tooltip(hover, tooltip)
    return tag


def list_well(
    parent: Any,
    tag: str,
    rows: int,
    row_h: int = ROW_H,
    width: int = W_XL,
    *,
    scope: Optional[LayoutScope] = None,
) -> str:
    """Bordered scroll list sized to ``rows`` rows. Add list_row items into it."""
    import dearpygui.dearpygui as dpg

    rows = max(1, int(rows))
    height = well_height(rows, row_h)
    dpg.add_child_window(parent=parent, tag=tag, width=width, height=height, border=True)
    key = str(tag)
    _WELL_INNER[key] = well_inner_width(width)
    _WELL_OUTER[key] = int(width)
    from samdesk_ui.scroll_box import register_well

    register_well(key)
    _record(scope, tag, width, height)
    active = _scope(scope)
    if active is not None:
        active._wells.append((key, int(width), rows, int(row_h)))
    return tag


_CELL_KINDS = frozenset({"button", "input", "int", "combo", "lamp", "spacer"})


def list_row(
    parent: Any,
    tag: str,
    cells: Sequence[Cell],
    *,
    total: Optional[int] = None,
    scope: Optional[LayoutScope] = None,
) -> str:
    """Fixed-height row of ``(kind, width, tag, options)`` cells.

    ``kind`` is one of button / input / int / combo / lamp / spacer. At most one cell
    may use ``FLEX`` as its width; it gets :func:`fit_width` of the others
    within ``total``. Inside a :func:`list_well`, the default total is that
    well's inner width so the row does not scroll sideways. ``apply_zoom``
    refits that flex cell after pixel snapping, including when this row's
    scope is not the scope that built the well. Pass ``total=`` to keep a
    fixed width instead.
    """
    import dearpygui.dearpygui as dpg

    well_tag: Optional[str] = None
    if total is None:
        parent_key = str(parent)
        if parent_key in _WELL_INNER:
            total = _WELL_INNER[parent_key]
            well_tag = parent_key
        else:
            total = W_XL
    specs = [_cell(c) for c in cells]
    flex = [s for s in specs if s[1] == FLEX]
    if len(flex) > 1:
        raise ValueError("list_row allows exactly one flex cell")
    fixed = [int(s[1]) for s in specs if s[1] != FLEX]
    flex_w = fit_width(*fixed, total=total)
    flex_tag = str(flex[0][2]) if flex else None

    with dpg.group(parent=parent, tag=tag, horizontal=True):
        for kind, width, cell_tag, opts in specs:
            w = flex_w if width == FLEX else int(width)
            if width == FLEX:
                _FLEX_TAGS.add(str(cell_tag))
            _build_cell(tag, kind, w, cell_tag, dict(opts), scope)
    if well_tag is not None and flex_tag is not None:
        active = _scope(scope)
        if active is not None:
            active._flex_rows.append((flex_tag, tuple(fixed), well_tag))
    return tag


def _cell(cell: Cell) -> tuple[str, Any, str, Mapping[str, Any]]:
    if len(cell) < 3:
        raise ValueError(f"list_row cell needs (kind, width, tag[, options]): {cell!r}")
    kind, width, cell_tag = cell[0], cell[1], cell[2]
    opts = cell[3] if len(cell) > 3 else {}
    if kind not in _CELL_KINDS:
        raise ValueError(f"unknown list_row cell kind {kind!r}")
    return kind, width, str(cell_tag), opts


def _build_cell(
    parent: str,
    kind: str,
    width: int,
    tag: str,
    opts: dict[str, Any],
    scope: Optional[LayoutScope],
) -> None:
    tip = opts.pop("tooltip", None)
    if kind == "button":
        button(parent, tag, opts.pop("label", ""), width, tooltip=tip, scope=scope, **opts)
    elif kind == "combo":
        combo(parent, tag, opts.pop("items", ()), width, tooltip=tip, scope=scope, **opts)
    elif kind == "input":
        text_input(parent, tag, width, tooltip=tip, scope=scope, **opts)
    elif kind == "int":
        int_input(parent, tag, width, tooltip=tip, scope=scope, **opts)
    elif kind == "spacer":
        spacer(parent, tag, width, scope=scope)
    else:
        dot = opts.pop("dot", f"{tag}::dot")
        lamp(parent, tag, dot, opts.pop("color", MUTED), tooltip=tip, scope=scope)


from samdesk_ui.mux import (  # noqa: E402
    cable_mux,
    mux_click,
    mux_parameters,
    mux_selected,
)
