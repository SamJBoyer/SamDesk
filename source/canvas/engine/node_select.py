"""Select Dear PyGui nodes and cables inside the live node editor.

Dear PyGui can query a selection and clear it, but it cannot set one. The
node editor is ImNodes, and ``SelectNode`` / ``SelectLink`` take the ids
ImNodes stored on its object pools — not Dear PyGui uuids. Those pools are
read from the editor context Dear PyGui leaves current after a frame.

The layout (pool offsets and record strides) matches the ImNodes vendored
with Dear PyGui 2.3. If a build moves that layout, reads fail closed and
selection is left untouched.
"""

from __future__ import annotations

import ctypes
import logging
from typing import Iterable, Mapping, Optional, Sequence

import dearpygui.dearpygui as dpg

log = logging.getLogger("samdesk.canvas")

Rect = tuple[float, float, float, float]

# ImObjectPool is four ImVectors (16 bytes each) on 64-bit: Pool, InUse,
# FreeList, IdMap. Nodes, pins, then links sit back to back on the editor.
_POOL = 64
_NODE_STRIDE = 112
_PIN_STRIDE = 52
_LINK_STRIDE = 24

_lib = None
_warned = False


class _ImVector(ctypes.Structure):
    _fields_ = (
        ("Size", ctypes.c_int),
        ("Capacity", ctypes.c_int),
        ("Data", ctypes.c_void_p),
    )


class _NodeRec:
    __slots__ = ("index", "im_id", "x", "y")

    def __init__(self, index: int, im_id: int, x: float, y: float) -> None:
        self.index = index
        self.im_id = im_id
        self.x = x
        self.y = y


class _LinkRec:
    __slots__ = ("im_id", "parent_a", "parent_b")

    def __init__(self, im_id: int, parent_a: int, parent_b: int) -> None:
        self.im_id = im_id
        self.parent_a = parent_a
        self.parent_b = parent_b


class _Layout:
    __slots__ = ("nodes", "links", "uuid_to_index")

    def __init__(
        self,
        nodes: list[_NodeRec],
        links: list[_LinkRec],
        uuid_to_index: dict[int, int],
    ) -> None:
        self.nodes = nodes
        self.links = links
        self.uuid_to_index = uuid_to_index


def normalize_box(a: Sequence[float], b: Sequence[float]) -> Rect:
    """Axis-aligned box covering both corners, in the same space as ``a``."""
    return (
        min(float(a[0]), float(b[0])),
        min(float(a[1]), float(b[1])),
        max(float(a[0]), float(b[0])),
        max(float(a[1]), float(b[1])),
    )


def rects_overlap(a: Rect, b: Rect) -> bool:
    """True when the two closed rectangles share any area, including an edge."""
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    return ax0 <= bx1 and bx0 <= ax1 and ay0 <= by1 and by0 <= ay1


def nodes_in_box(rects: Mapping[str, Rect], box: Rect) -> list[str]:
    """Tags whose screen rects meet ``box``, in mapping order."""
    return [tag for tag, rect in rects.items() if rects_overlap(rect, box)]


Segment = tuple[tuple[float, float], tuple[float, float]]


def content_rect_to_border(state: Mapping) -> Optional[Rect]:
    """Visual node border from a Dear PyGui node state.

    ``rect_min`` / ``rect_max`` are the content box, already inside the node
    padding. After the editor draws, ``rect_size`` is the padded border. The
    border is that size shifted back by half the difference.
    """
    rect_min = state.get("rect_min")
    rect_max = state.get("rect_max")
    size = state.get("rect_size")
    if (
        not rect_min
        or not rect_max
        or not size
        or len(rect_min) < 2
        or len(rect_max) < 2
        or len(size) < 2
    ):
        return None
    content_w = float(rect_max[0]) - float(rect_min[0])
    content_h = float(rect_max[1]) - float(rect_min[1])
    width = float(size[0])
    height = float(size[1])
    if width <= 0.0 or height <= 0.0 or content_w <= 0.0 or content_h <= 0.0:
        return None
    pad_x = max(0.0, (width - content_w) / 2.0)
    pad_y = max(0.0, (height - content_h) / 2.0)
    left = float(rect_min[0]) - pad_x
    top = float(rect_min[1]) - pad_y
    return (left, top, left + width, top + height)


def expand_rect(rect: Rect, pad: float) -> Rect:
    """Grow ``rect`` by ``pad`` on every side."""
    left, top, right, bottom = rect
    return (left - pad, top - pad, right + pad, bottom + pad)


def inset_rect(rect: Rect, margin: float) -> Optional[Rect]:
    """Shrink ``rect`` by ``margin`` on every side, or None when it vanishes."""
    left, top, right, bottom = rect
    left += margin
    top += margin
    right -= margin
    bottom -= margin
    if right <= left or bottom <= top:
        return None
    return (left, top, right, bottom)


def rect_contains(outer: Rect, inner: Rect) -> bool:
    """True when ``inner`` lies entirely inside the closed ``outer`` rect."""
    return (
        outer[0] <= inner[0]
        and outer[1] <= inner[1]
        and inner[2] <= outer[2]
        and inner[3] <= outer[3]
    )


def clip_segment(
    start: tuple[float, float], end: tuple[float, float], bounds: Rect
) -> Optional[Segment]:
    """The part of the segment inside the closed ``bounds``, or None."""
    x0, y0 = float(start[0]), float(start[1])
    x1, y1 = float(end[0]), float(end[1])
    left, top, right, bottom = bounds
    dx = x1 - x0
    dy = y1 - y0
    # Liang-Barsky against the four edges. A zero component that starts
    # outside rejects the whole segment.
    params = ((-dx, x0 - left), (dx, right - x0), (-dy, y0 - top), (dy, bottom - y0))
    u0, u1 = 0.0, 1.0
    for pi, qi in params:
        if pi == 0.0:
            if qi < 0.0:
                return None
            continue
        ratio = qi / pi
        if pi < 0.0:
            if ratio > u1:
                return None
            if ratio > u0:
                u0 = ratio
        else:
            if ratio < u0:
                return None
            if ratio < u1:
                u1 = ratio
    if u0 > u1:
        return None
    ax, ay = x0 + u0 * dx, y0 + u0 * dy
    bx, by = x0 + u1 * dx, y0 + u1 * dy
    if abs(bx - ax) + abs(by - ay) < 0.5:
        return None
    return (ax, ay), (bx, by)


def ring_segments(rect: Rect, bounds: Rect, pad: float = 0.0) -> list[Segment]:
    """Outline of ``rect`` expanded by ``pad``, clipped to ``bounds``.

    Sides that leave the board are cut off. The clip edge itself is not
    stroked, so the outline does not draw a line along a panel.
    """
    left, top, right, bottom = expand_rect(rect, pad)
    corners = ((left, top), (right, top), (right, bottom), (left, bottom))
    segments: list[Segment] = []
    for index in range(4):
        clipped = clip_segment(corners[index], corners[(index + 1) % 4], bounds)
        if clipped is not None:
            segments.append(clipped)
    return segments


def _bind():
    global _lib
    if _lib is not None:
        return _lib
    import dearpygui._dearpygui as raw

    lib = ctypes.CDLL(raw.__file__)
    get_ctx = lib._ZN7ImNodes17GetCurrentContextEv
    get_ctx.restype = ctypes.c_void_p
    clear_nodes = lib._ZN7ImNodes18ClearNodeSelectionEv
    clear_nodes.argtypes = []
    clear_nodes.restype = None
    select_node = lib._ZN7ImNodes10SelectNodeEi
    select_link = lib._ZN7ImNodes10SelectLinkEi
    node_selected = lib._ZN7ImNodes14IsNodeSelectedEi
    link_selected = lib._ZN7ImNodes14IsLinkSelectedEi
    for fn in (select_node, select_link):
        fn.argtypes = [ctypes.c_int]
        fn.restype = None
    for fn in (node_selected, link_selected):
        fn.argtypes = [ctypes.c_int]
        fn.restype = ctypes.c_bool
    _lib = {
        "ctx": get_ctx,
        "clear_nodes": clear_nodes,
        "select_node": select_node,
        "select_link": select_link,
        "node_selected": node_selected,
        "link_selected": link_selected,
    }
    return _lib


def _warn_once(message: str) -> None:
    global _warned
    if _warned:
        return
    _warned = True
    log.debug(message)


def _editor_ptr():
    ctx = _bind()["ctx"]()
    if not ctx:
        return None
    editor = ctypes.cast(ctx, ctypes.POINTER(ctypes.c_void_p))[1]
    return editor or None


def _vector(base: int) -> Optional[_ImVector]:
    if not base:
        return None
    return _ImVector.from_address(base)


def _in_use(pool_base: int, count: int) -> Optional[list[bool]]:
    flags = _vector(pool_base + 16)
    if flags is None or flags.Size < count or not flags.Data:
        return None
    if flags.Size > 100_000:
        return None
    return [bool(ctypes.c_ubyte.from_address(flags.Data + i).value) for i in range(count)]


def _item_id(tag) -> Optional[int]:
    if isinstance(tag, int) and not isinstance(tag, bool):
        return int(tag) if dpg.does_item_exist(tag) else None
    text = str(tag)
    if not dpg.does_item_exist(text):
        return None
    try:
        found = dpg.get_alias_id(text)
    except Exception:
        return None
    return int(found) if found else None


def _pos_key(x: float, y: float) -> tuple[float, float]:
    return (round(float(x), 1), round(float(y), 1))


def _shown_nodes(editor: str) -> list[int]:
    found: list[int] = []
    for child in dpg.get_item_children(editor, 1) or []:
        try:
            if not dpg.is_item_shown(child):
                continue
            kind = str(dpg.get_item_type(child))
        except Exception:
            continue
        if kind.endswith("mvNode"):
            found.append(int(child))
    return found


def _read_layout(editor: str) -> Optional[_Layout]:
    """Map live ImNodes records onto Dear PyGui node uuids, or None."""
    try:
        editor_ptr = _editor_ptr()
        if not editor_ptr:
            return None
        base = int(editor_ptr)
        node_pool = _vector(base)
        pin_pool = _vector(base + _POOL)
        link_pool = _vector(base + 2 * _POOL)
        if node_pool is None or pin_pool is None or link_pool is None:
            return None
        if not (0 <= node_pool.Size <= 10_000 and node_pool.Data):
            return None
        node_flags = _in_use(base, node_pool.Size)
        pin_flags = _in_use(base + _POOL, pin_pool.Size) if pin_pool.Size else []
        link_flags = _in_use(base + 2 * _POOL, link_pool.Size) if link_pool.Size else []
        if node_flags is None or pin_flags is None or link_flags is None:
            return None

        nodes: list[_NodeRec] = []
        for index in range(node_pool.Size):
            if not node_flags[index]:
                continue
            rec = node_pool.Data + index * _NODE_STRIDE
            nodes.append(
                _NodeRec(
                    index,
                    int(ctypes.c_int.from_address(rec).value),
                    float(ctypes.c_float.from_address(rec + 4).value),
                    float(ctypes.c_float.from_address(rec + 8).value),
                )
            )

        parents: dict[int, int] = {}
        if pin_pool.Size and pin_pool.Data:
            for index in range(pin_pool.Size):
                if not pin_flags[index]:
                    continue
                rec = pin_pool.Data + index * _PIN_STRIDE
                parent = int(ctypes.c_int.from_address(rec + 4).value)
                if parent < 0 or parent >= node_pool.Size:
                    return None
                parents[index] = parent

        links: list[_LinkRec] = []
        if link_pool.Size and link_pool.Data:
            for index in range(link_pool.Size):
                if not link_flags[index]:
                    continue
                rec = link_pool.Data + index * _LINK_STRIDE
                start = int(ctypes.c_int.from_address(rec + 4).value)
                end = int(ctypes.c_int.from_address(rec + 8).value)
                if start not in parents or end not in parents:
                    return None
                links.append(
                    _LinkRec(
                        int(ctypes.c_int.from_address(rec).value),
                        parents[start],
                        parents[end],
                    )
                )
    except Exception:
        _warn_once("node selection layout could not be read")
        return None

    by_pos: dict[tuple[float, float], int] = {}
    for uuid in _shown_nodes(editor):
        try:
            pos = dpg.get_item_pos(uuid)
        except Exception:
            return None
        if not pos or len(pos) < 2:
            return None
        key = _pos_key(pos[0], pos[1])
        if key in by_pos:
            return None
        by_pos[key] = uuid

    uuid_to_index: dict[int, int] = {}
    for rec in nodes:
        uuid = by_pos.get(_pos_key(rec.x, rec.y))
        if uuid is None:
            return None
        uuid_to_index[uuid] = rec.index
    if len(uuid_to_index) != len(nodes) or len(by_pos) != len(nodes):
        return None
    return _Layout(nodes, links, uuid_to_index)


def _select_node(im_id: int) -> None:
    api = _bind()
    if not api["node_selected"](im_id):
        api["select_node"](im_id)


def _select_link(im_id: int) -> None:
    api = _bind()
    if not api["link_selected"](im_id):
        api["select_link"](im_id)


def _select_indexes(layout: _Layout, indexes: set[int], *, clear_nodes: bool) -> None:
    api = _bind()
    im_by_index = {rec.index: rec.im_id for rec in layout.nodes}
    if clear_nodes:
        api["clear_nodes"]()
    for index in indexes:
        im_id = im_by_index.get(index)
        if im_id is not None:
            _select_node(im_id)
    for link in layout.links:
        if link.parent_a in indexes or link.parent_b in indexes:
            _select_link(link.im_id)


def replace_node_selection(editor: str, node_tags: Iterable) -> bool:
    """Select exactly these nodes, plus every cable touching one of them.

    Cables ImNodes already marked stay selected. Returns False when the
    editor's node records cannot be matched to Dear PyGui items.
    """
    if not dpg.does_item_exist(editor):
        return False
    layout = _read_layout(editor)
    if layout is None:
        _warn_once("node selection layout did not match the board")
        return False
    indexes: set[int] = set()
    for tag in node_tags:
        uuid = _item_id(tag)
        if uuid is None:
            continue
        index = layout.uuid_to_index.get(uuid)
        if index is not None:
            indexes.add(index)
    try:
        _select_indexes(layout, indexes, clear_nodes=True)
    except Exception:
        _warn_once("node selection could not be applied")
        return False
    return True


def select_cables_for_nodes(editor: str, minimum: int = 2) -> bool:
    """Select cables on the current node selection once it holds ``minimum`` nodes.

    One click keeps its cables alone. A multi-node selection pulls in every
    cable that starts or ends on one of those nodes, so a later Delete cuts
    the same set the box is showing.
    """
    if not dpg.does_item_exist(editor):
        return False
    try:
        selected = [int(item) for item in (dpg.get_selected_nodes(editor) or [])]
    except Exception:
        return False
    if len(selected) < minimum:
        return False
    layout = _read_layout(editor)
    if layout is None:
        return False
    indexes = {
        layout.uuid_to_index[uuid]
        for uuid in selected
        if uuid in layout.uuid_to_index
    }
    if len(indexes) < minimum:
        return False
    try:
        _select_indexes(layout, indexes, clear_nodes=False)
    except Exception:
        _warn_once("cable selection could not be applied")
        return False
    return True


class _ImVec2(ctypes.Structure):
    _fields_ = (("x", ctypes.c_float), ("y", ctypes.c_float))


_screen = None


def _screen_api():
    """ImNodes queries for the border the next draw will use.

    ``GetNodeScreenSpacePos`` returns the origin committed at the end of the
    last frame, which is where the coming frame lays the node out. The item
    rect Dear PyGui publishes was captured before that commit.
    """
    global _screen
    if _screen is not None:
        return _screen
    import dearpygui._dearpygui as raw

    lib = ctypes.CDLL(raw.__file__)
    screen = lib._ZN7ImNodes21GetNodeScreenSpacePosEi
    size = lib._ZN7ImNodes17GetNodeDimensionsEi
    for fn in (screen, size):
        fn.argtypes = [ctypes.c_int]
        fn.restype = _ImVec2
    _screen = {"screen": screen, "size": size}
    return _screen


def _live_im_ids() -> Optional[set[int]]:
    """ImNodes ids currently in the editor pool, or None when it cannot be read."""
    try:
        editor_ptr = _editor_ptr()
        if not editor_ptr:
            return None
        base = int(editor_ptr)
        node_pool = _vector(base)
        if node_pool is None or not node_pool.Data or not (0 <= node_pool.Size <= 10_000):
            return None
        flags = _in_use(base, node_pool.Size)
        if flags is None:
            return None
        ids: set[int] = set()
        for index in range(node_pool.Size):
            if not flags[index]:
                continue
            rec = node_pool.Data + index * _NODE_STRIDE
            ids.add(int(ctypes.c_int.from_address(rec).value))
        return ids
    except Exception:
        _warn_once("node border pool could not be read")
        return None


def node_im_ids(editor: str) -> dict[int, int]:
    """Map Dear PyGui node uuids to ImNodes ids when the pool matches the board.

    An empty map means the match failed — during a drag the item position
    still shows the previous frame, so the caller keeps the last good map.
    """
    layout = _read_layout(editor)
    if layout is None:
        return {}
    by_index = {rec.index: rec.im_id for rec in layout.nodes}
    return {
        uuid: by_index[index]
        for uuid, index in layout.uuid_to_index.items()
        if index in by_index
    }


def refresh_node_ids(editor: str, cache: dict[int, int]) -> None:
    """Replace ``cache`` when the board matches; otherwise drop dead ids."""
    fresh = node_im_ids(editor)
    if fresh:
        cache.clear()
        cache.update(fresh)
        return
    alive = _live_im_ids()
    if alive is None:
        cache.clear()
        return
    for uuid in [key for key, im_id in cache.items() if im_id not in alive]:
        del cache[uuid]


def visual_screen_rect(im_id: int) -> Optional[Rect]:
    """Border rectangle ImNodes will draw for ``im_id`` this frame."""
    alive = _live_im_ids()
    if not alive or im_id not in alive:
        return None
    try:
        api = _screen_api()
        origin = api["screen"](int(im_id))
        size = api["size"](int(im_id))
    except Exception:
        _warn_once("node border could not be read")
        return None
    width = float(size.x)
    height = float(size.y)
    if width <= 0.0 or height <= 0.0:
        return None
    left = float(origin.x)
    top = float(origin.y)
    return (left, top, left + width, top + height)


def border_rect(tag, cache: Mapping[int, int]) -> Optional[Rect]:
    """Screen border for a hosted node.

    Prefers the ImNodes border, which already includes the drag committed
    last frame. The item-state border is the fallback and lags that drag.
    """
    uuid = _item_id(tag)
    if uuid is not None:
        im_id = cache.get(uuid)
        if im_id is not None:
            rect = visual_screen_rect(int(im_id))
            if rect is not None:
                return rect
    if not dpg.does_item_exist(tag):
        return None
    try:
        state = dpg.get_item_state(tag) or {}
    except Exception:
        return None
    return content_rect_to_border(state)
