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

log = logging.getLogger("megadesk.canvas")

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
