"""Layout checks for every catalog node, rendered alone through ``node_harness``.

For each node, each fixture state it offers, at zoom 1.0 and 2.0: no clipped
text, no overflow past the node padding, no large empty regions, token widths
on interactive items, proportional zoom, and a tooltip on every interactive
item. Nodes not yet on ``megadesk_contracts.layout`` are xfailed below; remove
an entry when that node is migrated. The golden node (``git``) must never be
listed.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

import node_harness as nh
from megadesk_contracts import layout

pytestmark = pytest.mark.canvas

KNOWN_FAILING: dict[str, str] = {
    "agent": "face row drifts at 2x: spacing not registered for zoom",
    "chroma": "off-token widths (259px combo, 40px knobs); knobs do not zoom; no tooltips",
    "cloud_factory": "columns overflow the content window; 208px buttons do not zoom",
    "cloud_remote": "408px combo; columns overflow at 2x; buttons and lamp do not zoom",
    "oscillator": "off-token combo and slider widths; no tooltips",
    "pr_manager": "fixed 560x110 content window mostly empty; 53px depth input, no tooltip",
    "pulse": "timer 72px and pulse 26px are off the width tokens",
    "squad": "faces row drifts at 2x: spacing not registered for zoom",
    "stage": "off-token combo and slider widths; no tooltips",
    "work_dispatcher": "widths from panel width; label combo does not zoom; body mostly empty",
}

ZOOM_TOLERANCE_PX = 2.0
MIN_COVERAGE = 0.70

INTERACTIVE = frozenset(
    f"mvAppItemType::{name}"
    for name in (
        "mvButton",
        "mvCombo",
        "mvInputText",
        "mvInputInt",
        "mvInputFloat",
        "mvSliderInt",
        "mvSliderFloat",
        "mvKnobFloat",
        "mvListbox",
        "mvCheckbox",
        "mvRadioButton",
        "mvColorEdit",
    )
)
# Checkbox and radio sizes come from the font, not a width.
FREE_WIDTH = frozenset({"mvAppItemType::mvCheckbox", "mvAppItemType::mvRadioButton"})
CONTAINERS = frozenset(
    f"mvAppItemType::{name}"
    for name in ("mvGroup", "mvChildWindow", "mvNodeAttribute", "mvTooltip", "mvTheme")
)
TEXTY = frozenset({"mvAppItemType::mvText", "mvAppItemType::mvButton"})


@dataclass
class Item:
    id: int
    tag: str
    kind: str
    rect: nh.Rect
    label: str
    clip: nh.Rect | None
    tooltip: bool


@dataclass
class Frame:
    zoom: float
    node: nh.Rect
    items: dict[int, Item]
    font: str | None


def _cases() -> list:
    from engine.megadesk_registry import all_fe_specs, discover_megadesk_frontends

    discover_megadesk_frontends()
    params = []
    for spec in sorted(all_fe_specs(), key=lambda s: s.name):
        marks = []
        reason = KNOWN_FAILING.get(spec.name)
        if reason:
            marks.append(pytest.mark.xfail(reason=reason, strict=False))
        for state in nh.available_states(spec.name):
            params.append(pytest.param(spec.name, state, marks=marks, id=f"{spec.name}-{state}"))
    return params


@pytest.fixture(scope="module")
def stage():
    with nh.NodeStage() as booted:
        yield booted


def _label(item: int, kind: str) -> str:
    import dearpygui.dearpygui as dpg

    if kind == "mvAppItemType::mvText":
        return str(dpg.get_value(item) or "")
    if kind == "mvAppItemType::mvButton":
        return str(dpg.get_item_configuration(item).get("label") or "")
    return ""


def _has_tooltip(item: int) -> bool:
    import dearpygui.dearpygui as dpg

    parent = dpg.get_item_parent(item)
    siblings = nh._children(parent) if parent else []
    try:
        idx = siblings.index(item)
    except ValueError:
        return False
    if idx + 1 < len(siblings) and nh.item_type(siblings[idx + 1]) == "mvAppItemType::mvTooltip":
        return True
    # A lamp-style wrapper group carries the tooltip for its only child.
    if parent and nh.item_type(parent) == "mvAppItemType::mvGroup" and len(siblings) == 1:
        return _has_tooltip(parent)
    return False


def _clip_rect(item: int) -> nh.Rect | None:
    """Nearest scrolling ancestor inside the node: text past it is clipped."""
    import dearpygui.dearpygui as dpg

    cur = dpg.get_item_parent(item)
    while cur:
        if nh.item_type(cur) == "mvAppItemType::mvChildWindow":
            return nh.item_rect(cur)
        if nh.item_type(cur) == "mvAppItemType::mvNode":
            return None
        cur = dpg.get_item_parent(cur)
    return None


def _measure(stage: nh.NodeStage, zoom: float) -> Frame:
    import dearpygui.dearpygui as dpg
    from engine.fonts import node_font_tag

    stage.set_zoom(zoom)
    node = stage.node_rect()
    assert node is not None, "node never laid out"
    items: dict[int, Item] = {}
    for item in stage.node_items():
        kind = nh.item_type(item)
        rect = nh.item_rect(item)
        if rect is None or kind == "mvAppItemType::mvTooltip":
            continue
        items[item] = Item(
            id=item,
            tag=dpg.get_item_alias(item) or str(item),
            kind=kind,
            rect=rect,
            label=_label(item, kind),
            clip=_clip_rect(item),
            tooltip=_has_tooltip(item) if kind in INTERACTIVE else True,
        )
    return Frame(zoom, node, items, node_font_tag(zoom))


_FRAMES: dict[tuple[str, str], tuple[Frame, Frame]] = {}


def _frames(stage: nh.NodeStage, name: str, state: str) -> tuple[Frame, Frame]:
    key = (name, state)
    if key not in _FRAMES:
        stage.host(name, state)
        _FRAMES[key] = (_measure(stage, 1.0), _measure(stage, 2.0))
    return _FRAMES[key]


def _short(tag: str) -> str:
    return tag.rsplit("::", 1)[-1] if "::" in tag else tag


def _clipped_text(frame: Frame) -> list[str]:
    import dearpygui.dearpygui as dpg

    pad = layout.FRAME_PADDING[0] * frame.zoom
    out = []
    for it in frame.items.values():
        if it.kind not in TEXTY or not it.label.strip():
            continue
        if it.kind == "mvAppItemType::mvButton":
            size = dpg.get_text_size(it.label, font=frame.font) if frame.font else None
            if size and size[0] > it.rect.w - 2 * pad + 1:
                out.append(f"{_short(it.tag)} label {it.label!r} wider than its button")
        if it.clip is not None and it.rect.right > it.clip.right + 1:
            out.append(f"{_short(it.tag)} text {it.label[:24]!r} runs past its list")
    return out


def _overflow(frame: Frame) -> list[str]:
    px = layout.NODE_PADDING[0] * frame.zoom
    py = layout.NODE_PADDING[1] * frame.zoom
    n = frame.node
    out = []
    for it in frame.items.values():
        r = it.rect
        if r.w <= 0 or r.h <= 0:
            continue
        if (
            r.x < n.x + px - 1
            or r.right > n.right - px + 1
            or r.y < n.y - 1
            or r.bottom > n.bottom - py + 1
        ):
            out.append(f"{_short(it.tag)} {it.kind.split('::')[-1]} outside the node padding")
    return out


def _union(spans: list[tuple[float, float]], lo: float, hi: float) -> float:
    total, end = 0.0, lo
    for a, b in sorted(spans):
        a, b = max(a, end, lo), min(b, hi)
        if b > a:
            total += b - a
            end = b
    return total


def _coverage(frame: Frame) -> list[str]:
    leaves = [
        it.rect
        for it in frame.items.values()
        if it.rect.w > 0 and it.rect.h > 0 and it.kind not in CONTAINERS
    ]
    wells = [
        it.rect
        for it in frame.items.values()
        if it.kind == "mvAppItemType::mvChildWindow" and _is_well(it.id)
    ]
    rects = leaves + wells
    if not rects:
        return ["node draws nothing inside its body"]
    px = layout.NODE_PADDING[0] * frame.zoom
    py = layout.NODE_PADDING[1] * frame.zoom
    left, right = frame.node.x + px, frame.node.right - px
    top, bottom = min(r.y for r in rects), frame.node.bottom - py
    out = []
    width_cov = _union([(r.x, r.right) for r in rects], left, right) / max(1.0, right - left)
    height_cov = _union([(r.y, r.bottom) for r in rects], top, bottom) / max(1.0, bottom - top)
    if width_cov < MIN_COVERAGE:
        out.append(f"content spans {width_cov:.0%} of the node width")
    if height_cov < MIN_COVERAGE:
        out.append(f"content spans {height_cov:.0%} of the node height")
    return out


def _is_well(item: int) -> bool:
    import dearpygui.dearpygui as dpg

    return bool(dpg.get_item_configuration(item).get("border"))


def _widths(frame: Frame) -> list[str]:
    out = []
    for it in frame.items.values():
        sized = it.kind in INTERACTIVE and it.kind not in FREE_WIDTH
        well = it.kind == "mvAppItemType::mvChildWindow" and _is_well(it.id)
        if not (sized or well) or layout.is_flex(it.tag):
            continue
        if int(round(it.rect.w)) not in layout.ALLOWED_WIDTHS:
            out.append(f"{_short(it.tag)} is {it.rect.w:.0f}px wide, not a width token")
    return out


def _zoom(one: Frame, two: Frame) -> list[str]:
    ratio = two.zoom / one.zoom
    tol = ZOOM_TOLERANCE_PX
    out = []
    for item, a in one.items.items():
        b = two.items.get(item)
        if b is None or a.rect.w <= 0:
            continue
        dx1, dy1 = a.rect.x - one.node.x, a.rect.y - one.node.y
        dx2, dy2 = b.rect.x - two.node.x, b.rect.y - two.node.y
        if (
            abs(b.rect.w - a.rect.w * ratio) > tol
            or abs(b.rect.h - a.rect.h * ratio) > tol
            or abs(dx2 - dx1 * ratio) > tol
            or abs(dy2 - dy1 * ratio) > tol
        ):
            out.append(
                f"{_short(a.tag)} {a.rect.w:.0f}x{a.rect.h:.0f} became "
                f"{b.rect.w:.0f}x{b.rect.h:.0f} at {two.zoom:g}x"
            )
    return out


def _tooltips(frame: Frame) -> list[str]:
    return [
        f"{_short(it.tag)} {it.kind.split('::')[-1]} has no tooltip"
        for it in frame.items.values()
        if not it.tooltip
    ]


def test_golden_node_is_never_xfailed() -> None:
    assert "git" not in KNOWN_FAILING


def test_merge_list_fits_at_wheel_zoom(stage: nh.NodeStage) -> None:
    """Wheel zoom is 1.1^n. Scaling the well as one blob clips the last row."""
    import dearpygui.dearpygui as dpg

    stage.host("auto_integrate", "many")
    scroll = f"{stage.member.hosted_tag()}::issue_scroll"
    for zoom in (1.21, 0.909, 1.9487):
        stage.set_zoom(zoom)
        assert dpg.get_x_scroll_max(scroll) == 0, zoom
        assert dpg.get_y_scroll_max(scroll) == 0, zoom


@pytest.mark.parametrize(("name", "state"), _cases())
def test_node_layout(stage: nh.NodeStage, name: str, state: str) -> None:
    one, two = _frames(stage, name, state)
    problems: list[str] = []
    for frame in (one, two):
        tag = f"@{frame.zoom:g}x"
        problems += [f"{tag} clipped: {p}" for p in _clipped_text(frame)]
        problems += [f"{tag} overflow: {p}" for p in _overflow(frame)]
        problems += [f"{tag} empty: {p}" for p in _coverage(frame)]
    problems += [f"width: {p}" for p in _widths(one)]
    problems += [f"zoom: {p}" for p in _zoom(one, two)]
    problems += [f"tooltip: {p}" for p in _tooltips(one)]
    assert not problems, f"{name} [{state}] layout problems:\n  " + "\n  ".join(problems)
