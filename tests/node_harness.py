"""Host one catalog node on a bare canvas so it can be rendered and measured.

Shared by ``scripts/node_preview.py`` (PNG per state and zoom) and
``tests/test_node_layout.py`` (layout assertions). The node goes through
``SamDeskMember.open_on_graph`` — the same ``FeSpec.build`` path, parent, and
content tags as the live canvas — inside a node editor themed by
``samdesk_canvas.board.theme``. Zoom follows ``DisplayEngine.zoom_by``: theme metrics, node
font, member content size, then each node's registered zoom hooks.

Fixture states come from an optional ``preview_fixtures(state) -> dict | None``
next to the node's app. The dict may hold ``parameters`` (built into the spec
like a saved graph) and ``feed`` (``callable(tag_prefix)`` that fills the
node's UI queue with fake data). ``None`` means the state does not apply.
Nodes without fixtures render only ``empty``.

No Redis or network: ``redis_connect`` and GitHub requests fail fast.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Iterator, Optional

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "source"

NODE_SOURCE_DIRS = (
    "contracts",
    "ui",
    "engine",
    "canvas",
    "supervisor",
    "nodes/TicketDispatcher",
    "nodes/MergeResolver",
    "nodes/TestDispatcher",
    "nodes/CursorCloudFactory",
    "nodes/CursorRemoteFactory",
    "nodes/Pulse",
    "nodes/VisionBoard",
    "nodes/GhAccessNode",
    "nodes/IssueBuilder",
    "nodes/Model",
    "nodes/WorkStage",
    "nodes/Switch",
    "nodes/Webhook",
)
sys.path.insert(0, str(SOURCE / "engine"))
for _part in reversed(NODE_SOURCE_DIRS):
    _path = str(SOURCE / _part)
    if _path not in sys.path:
        sys.path.insert(0, _path)

import dearpygui.dearpygui as dpg  # noqa: E402

STATES = ("empty", "one", "many", "long")
ZOOMS = (1.0, 2.0)
NODE_POS = (40.0, 40.0)
WARMUP_FRAMES = 6
UNREACHABLE_REDIS = "redis://127.0.0.1:6390/0"


class OfflineError(ConnectionError):
    """Raised by stubbed network calls inside the preview harness."""


def _offline_redis(*_args: Any, **_kwargs: Any) -> Any:
    raise OfflineError("node preview runs offline")


def _offline_github(*_args: Any, **_kwargs: Any) -> tuple[bool, Any, str]:
    return False, None, "node preview runs offline"


def _stub_network() -> list[tuple[ModuleType, str, Any]]:
    """Swap every loaded ``redis_connect`` / ``github_request`` for a fast failure."""
    from samdesk_contracts import human_gate, supervisor_client

    stubs = {
        "redis_connect": (supervisor_client.redis_connect, _offline_redis),
        "github_request": (human_gate.github_request, _offline_github),
    }
    patched: list[tuple[ModuleType, str, Any]] = []
    for module in list(sys.modules.values()):
        for name, (original, stub) in stubs.items():
            if getattr(module, name, None) is original:
                patched.append((module, name, original))
                setattr(module, name, stub)
    return patched


def _restore(patched: list[tuple[ModuleType, str, Any]]) -> None:
    for module, name, original in patched:
        setattr(module, name, original)


def fixture_source(spec: Any) -> Optional[Callable[[str], Optional[dict]]]:
    """The node's ``preview_fixtures`` (build module, or the app it imports)."""
    build = getattr(spec, "build", None)
    if build is None:
        return None
    candidates = [getattr(build, "__module__", None)]
    for value in (getattr(build, "__globals__", None) or {}).values():
        if callable(value):
            candidates.append(getattr(value, "__module__", None))
    for name in candidates:
        module = sys.modules.get(name or "")
        fn = getattr(module, "preview_fixtures", None)
        if callable(fn):
            return fn
    return None


def available_states(name: str) -> list[str]:
    """States a node can render. ``empty`` always; the rest need fixtures."""
    from samdesk_canvas.board.samdesk_registry import get_fe_spec

    spec = get_fe_spec(name)
    fixtures = fixture_source(spec) if spec is not None else None
    if fixtures is None:
        return ["empty"]
    states = ["empty"]
    for state in STATES[1:]:
        if fixtures(state) is not None:
            states.append(state)
    return states


@dataclass
class Rect:
    x: float
    y: float
    w: float
    h: float

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h


def item_rect(item: Any) -> Optional[Rect]:
    try:
        state = dpg.get_item_state(item)
    except Exception:
        return None
    rmin = state.get("rect_min")
    rsize = state.get("rect_size")
    if rmin is None or rsize is None:
        return None
    return Rect(float(rmin[0]), float(rmin[1]), float(rsize[0]), float(rsize[1]))


class NodeStage:
    """A bare DPG context with the canvas theme, one node editor, and a graph bus."""

    def __init__(self, *, width: int = 1400, height: int = 900) -> None:
        self.width = width
        self.height = height
        self.bus: Any = None
        self.member: Any = None
        self.zoom = 1.0
        self._patched: list = []
        self._booted = False

    def boot(self) -> "NodeStage":
        os.environ["REDIS_URL"] = UNREACHABLE_REDIS
        from samdesk_canvas.board import theme
        from samdesk_canvas.board.cables import CableGraph
        from samdesk_canvas.board.samdesk_member import NODE_EDITOR
        from samdesk_canvas.board.samdesk_registry import discover_samdesk_frontends
        from samdesk_ui import frame_pump
        from samdesk_ui.cables import bind_graph

        discover_samdesk_frontends()
        self._patched = _stub_network()
        frame_pump.reset()
        dpg.create_context()
        dpg.configure_app(anti_aliased_lines=True, anti_aliased_fill=True)
        theme.reset_node_themes()
        theme.bind_ui_fonts()
        theme.apply_global_theme()
        with dpg.window(tag="node_stage", no_title_bar=True, no_move=True, no_resize=True):
            dpg.add_node_editor(tag=NODE_EDITOR, minimap=False)
        self.bus = CableGraph()
        self.bus.ensure_themes()
        bind_graph(self.bus)
        dpg.create_viewport(title="node preview", width=self.width, height=self.height,
                            x_pos=0, y_pos=0)
        dpg.setup_dearpygui()
        dpg.show_viewport()
        dpg.set_primary_window("node_stage", True)
        self._booted = True
        self.pump(2)
        return self

    def shutdown(self) -> None:
        if not self._booted:
            return
        from samdesk_canvas.board.theme import reset_node_themes
        from samdesk_ui import frame_pump
        from samdesk_ui.cables import bind_graph

        self.remove()
        frame_pump.reset()
        reset_node_themes()
        bind_graph(None)
        try:
            dpg.destroy_context()
        finally:
            _restore(self._patched)
            self._patched = []
            self._booted = False

    def __enter__(self) -> "NodeStage":
        return self.boot()

    def __exit__(self, *_exc: object) -> None:
        self.shutdown()

    def pump(self, n: int = 1) -> None:
        import time

        for _ in range(max(0, int(n))):
            if not dpg.is_dearpygui_running():
                break
            self.bus.tick(1 / 60)
            dpg.render_dearpygui_frame()
            time.sleep(0.005)

    def host(self, name: str, state: str = "empty") -> Any:
        """Drop ``name`` in ``state`` at zoom 1. Replaces any hosted node."""
        from samdesk_canvas.board.samdesk_member import SamDeskMember
        from samdesk_canvas.board.samdesk_registry import get_fe_spec

        self.remove()
        spec = get_fe_spec(name)
        if spec is None:
            raise LookupError(f"{name!r} is not in the node catalog")
        fixtures = fixture_source(spec)
        data: dict = {}
        if state != "empty":
            data = (fixtures(state) if fixtures else None) or {}
            if not data:
                raise LookupError(f"{name!r} has no {state!r} preview fixture")
        elif fixtures is not None:
            data = fixtures("empty") or {}
        parameters = data.get("parameters") or None
        if parameters:
            spec = get_fe_spec(name, parameters) or spec
        self.member = SamDeskMember(spec, position=NODE_POS, parameters=parameters)
        self.member.open_on_graph()
        self.zoom = 1.0
        self.set_zoom(1.0)
        self.pump(WARMUP_FRAMES)
        feed = data.get("feed")
        if callable(feed):
            feed(self.member.hosted_tag())
            self.pump(WARMUP_FRAMES)
        return self.member

    def remove(self) -> None:
        if self.member is None:
            return
        try:
            self.member.destroy_node()
        finally:
            self.bus.hooks.clear()
            self.member = None

    def set_zoom(self, zoom: float) -> None:
        """Apply ``zoom`` the way ``DisplayEngine.zoom_by`` does, node origin fixed."""
        from samdesk_canvas.board.fonts import bind_font_tree, node_font_tag
        from samdesk_canvas.board.theme import apply_theme_zoom
        from samdesk_ui.zoom import scaled_span

        self.zoom = float(zoom)
        self.bus.zoom = self.zoom
        apply_theme_zoom(self.zoom)
        member = self.member
        tag = member.hosted_tag()
        content = member.content_tag()
        if dpg.does_item_exist(tag):
            dpg.set_item_pos(tag, list(NODE_POS))
        if dpg.does_item_exist(content):
            dpg.configure_item(
                content,
                width=scaled_span(0.0, member.width, self.zoom),
                height=scaled_span(0.0, member.height, self.zoom),
            )
        font = node_font_tag(self.zoom)
        if font and dpg.does_item_exist(tag):
            bind_font_tree(tag, font)
        self.bus.apply_zoom_hooks(self.zoom)
        self.pump(WARMUP_FRAMES)

    # --- measurement ---

    def node_rect(self) -> Optional[Rect]:
        """The node's drawn rect. DPG reports ``rect_min`` inside the node padding."""
        from samdesk_ui.layout import NODE_PADDING
        from samdesk_ui.zoom import snap_style

        rect = item_rect(self.member.hosted_tag())
        if rect is None:
            return None
        pad_x = snap_style(NODE_PADDING[0] * self.zoom, NODE_PADDING[0])
        pad_y = snap_style(NODE_PADDING[1] * self.zoom, NODE_PADDING[1])
        return Rect(rect.x - pad_x, rect.y - pad_y, rect.w, rect.h)

    def content_root(self) -> str:
        """Where the node's own widgets live: the content window, or the node itself."""
        content = self.member.content_tag()
        return content if dpg.does_item_exist(content) else self.member.hosted_tag()

    def canvas_chrome(self) -> set[int]:
        """Item ids the canvas owns inside the node (the caption row)."""
        caption = f"{self.member.hosted_tag()}::caption"
        if not dpg.does_item_exist(caption):
            return set()
        owned: set[int] = set()
        stack = [dpg.get_alias_id(caption)]
        while stack:
            cur = stack.pop()
            owned.add(cur)
            stack.extend(_children(cur))
        return owned

    def node_items(self) -> Iterator[int]:
        """Every item the node built, skipping canvas chrome and tooltips' insides."""
        chrome = self.canvas_chrome()
        stack = list(reversed(_children(self.content_root())))
        while stack:
            item = stack.pop()
            if item in chrome or not _shown(item):
                continue
            yield item
            if item_type(item) in _OPAQUE:
                continue
            stack.extend(reversed(_children(item)))

    # --- output ---

    def screenshot(self, path: Path, *, margin: int = 12, crop: bool = True) -> Path:
        """Write the frame buffer, cropped to the node's rect (plus pins), to ``path``.

        Encodes with ``scripts/preview.encode_png`` so the container needs no Pillow.
        """
        if str(ROOT / "tools" / "scripts") not in sys.path:
            sys.path.insert(0, str(ROOT / "tools" / "scripts"))
        from preview import encode_png

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.pump(2)
        rect = self.node_rect() if crop else None
        grabbed: dict[str, Any] = {}
        dpg.output_frame_buffer(callback=lambda _s, data: grabbed.setdefault("buf", data))
        for _ in range(10):
            self.pump(1)
            if "buf" in grabbed:
                break
        buf = grabbed.get("buf")
        if buf is None:
            raise RuntimeError("frame buffer never arrived; is the viewport shown?")
        width, height = int(buf.get_width()), int(buf.get_height())
        x0, y0, x1, y1 = 0, 0, width, height
        margin = int(round(margin * self.zoom))
        if rect is not None:
            x0 = max(0, int(rect.x) - margin)
            y0 = max(0, int(rect.y) - margin)
            x1 = min(width, int(rect.right) + margin)
            y1 = min(height, int(rect.bottom) + margin)
        pixels = memoryview(buf)
        rgb = bytearray()
        for y in range(y0, y1):
            start = (y * width + x0) * 4
            row = pixels[start : start + (x1 - x0) * 4]
            for i in range(0, len(row), 4):
                rgb += bytes(
                    (
                        int(row[i] * 255 + 0.5),
                        int(row[i + 1] * 255 + 0.5),
                        int(row[i + 2] * 255 + 0.5),
                    )
                )
        path.write_bytes(encode_png(x1 - x0, y1 - y0, bytes(rgb)))
        return path


_OPAQUE = frozenset(
    {
        "mvAppItemType::mvTooltip",
        "mvAppItemType::mvDrawlist",
        "mvAppItemType::mvPlot",
        "mvAppItemType::mvTheme",
    }
)


def item_type(item: Any) -> str:
    try:
        return dpg.get_item_type(item) or ""
    except Exception:
        return ""


def _shown(item: Any) -> bool:
    try:
        return bool(dpg.get_item_configuration(item).get("show", True))
    except Exception:
        return False


def _children(item: Any) -> list[int]:
    try:
        slots = dpg.get_item_children(item) or {}
    except Exception:
        return []
    if isinstance(slots, dict):
        out: list[int] = []
        for kids in slots.values():
            out.extend(kids or ())
        return out
    return list(slots)


def preview_path(out_dir: Path, name: str, state: str, zoom: float) -> Path:
    return Path(out_dir) / f"{name}_{state}_{zoom:g}.png"
