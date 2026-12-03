"""Display engine: SamDesk FE nodes hosted in a Dear PyGui node_editor.

The canvas panel (``panels/canvas.py``) owns one of these as its board. The
SamDesk Engine owns the viewport, chrome, and frame; this class owns what is
on the board: drop, delete, cables, zoom / pan, and graph files. It reports to
other panels over local pub/sub (``ENGINE:STATUS``, ``CANVAS:SELECTED``,
``CANVAS:GRAPH``).

Since #504 the board is a **viewer** of the selected graph's runner
(``self.viewer``, :class:`samdesk_canvas.board.viewer.BoardViewer`): it runs
no node logic and launches no back-end; every design edit is a design command
and the board follows the runner's document. Selection, zoom, pan, layout and
the minimap stay here.

``local_logic=True`` is the board as it was before #504 (node logic hosted in
this process, back-ends launched with ``LAUNCHREQUEST``). Only the test
harness passes it, for the node-logic tests wave 5 moves to the headless job;
the operator app never does.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping, Optional

import dearpygui.dearpygui as dpg

from samdesk_contracts import pubsub
from samdesk_ui import hit_test
from samdesk_ui.scroll_box import claims_wheel
from samdesk_ui.cables import bind_graph
from samdesk_contracts.chrome import SIGNAL

from samdesk_canvas.board.cables import CableGraph
from samdesk_canvas.board.fonts import bind_font_tree, node_font_tag
from samdesk_ui import node_select
from samdesk_canvas.board.graph_model import (
    GraphError,
    GraphModel,
    available_graphs,
    graph_path_for_name,
    graphs_dir,
    is_graph_file,
    remember_last_graph,
    write_empty_graph,
)
from samdesk_canvas.board.samdesk_member import (
    NODE_EDITOR,
    SamDeskMember,
    destroy_hosted_node,
    hosted_node_tag,
    member_id_from_hosted_tag,
)
from samdesk_canvas.board.samdesk_registry import get_fe_spec, parse_palette_key
from samdesk_canvas.board.modules import next_module_name, parse_module_key, read_module, save_module
from samdesk_canvas.board.theme import apply_theme_zoom
from samdesk_canvas.board.zoom import (
    ZOOM_MIN,
    display_to_world,
    pan_after_zoom,
    scaled_span,
    screen_to_grid,
    snap_point_to_unit,
    snap_to_unit,
    world_to_display,
    zoom_after_wheel,
)

# A running back-end: ``(endpoint, member_id)``. Each graph member has its own.
BackendKey = tuple[str, str]

log = logging.getLogger("samdesk.canvas")

EDITOR_HOST_TAG = "graph_editor_host"
REF_NODE = "graph_ref_node"
PAYLOAD_TYPE = "SAMDESK_NODE"
MINIMAP_LOCATION = dpg.mvNodeMiniMap_Location_BottomRight
SELECTION_LAYER = "graph_selection_layer"
# Signal outline sits just outside the node border. The stroke is centered
# on that path, so the board clip is inset by half the thickness.
RING_PAD = 3.0
RING_THICKNESS = 2.0
# A click shorter than this is not a box. ImNodes still handles the click.
BOX_DRAG_PX = 8.0
# Screen pixels per second while an arrow is held. Middle-drag is the mouse
# path; arrows are the trackpad stand-in. Dear PyGui does not expose the node
# editor's own pan, so this shifts the same view offset wheel-zoom uses.
ARROW_PAN_PX_PER_SEC = 640.0
# How far, in screen pixels, a settling node may jump to share an edge or a
# center with another node. X and Y magnetize on their own.
NODE_SNAP_PX = 8.0
# Widgets that already use the arrows. Panning would steal the caret or the
# highlighted row.
_ARROW_WIDGETS = (
    "InputText",
    "InputInt",
    "InputFloat",
    "InputDouble",
    "Slider",
    "DragFloat",
    "DragInt",
    "DragDouble",
    "Combo",
    "Listbox",
    "Menu",
)


@dataclass
class _HeightPad:
    """Reference height of one hosted node, and the spacer that restores it.

    ``h1`` is the node's border height at zoom 1. A node dropped while zoomed
    stores ``natural / zoom`` instead. ``arm`` is the one frame after a zoom
    change: that sample can still be the previous layout, so it must not be
    read as the node growing.
    """

    h1: float | None = None
    natural: int | None = None
    zoom: float | None = None
    spacer: int = 0
    arm: bool = False


# A node rect in world units: origin x, origin y, width, height.
_SnapRect = tuple[float, float, float, float]


def node_snap_threshold(zoom: float) -> float:
    """World-unit magnet radius. The same on-screen distance at every zoom."""
    scale = abs(float(zoom))
    if scale < 1e-6:
        scale = 1.0
    return NODE_SNAP_PX / scale


def _member_size(member) -> tuple[float, float]:
    def span(name: str) -> float:
        try:
            return max(0.0, float(getattr(member, name, 0.0) or 0.0))
        except (TypeError, ValueError):
            return 0.0

    return span("width"), span("height")


def _display_drifted(display: tuple[float, float], expected) -> bool:
    return (
        abs(display[0] - float(expected[0])) > 0.5
        or abs(display[1] - float(expected[1])) > 0.5
    )


def _axis_deltas(
    origin: float, size: float, peer_origin: float, peer_size: float
) -> list[float]:
    """Shifts that line this node up with one peer on a single axis.

    Earlier entries win a tie: shared leading edge, shared trailing edge,
    shared center, then sitting flush against the peer.
    """
    end = origin + size
    peer_end = peer_origin + peer_size
    return [
        peer_origin - origin,
        peer_end - end,
        (peer_origin + peer_size * 0.5) - (origin + size * 0.5),
        peer_end - origin,
        peer_origin - end,
    ]


def _best_delta(deltas: Iterable[float], threshold: float) -> Optional[float]:
    best: Optional[float] = None
    for delta in deltas:
        if abs(delta) > threshold:
            continue
        if best is None or abs(delta) < abs(best):
            best = delta
    return best


def magnet_delta(
    rects: Iterable[_SnapRect],
    peers: Iterable[_SnapRect],
    threshold: float,
) -> tuple[float, float, bool, bool]:
    """One shift that pulls every rect toward peer edges and centers.

    X and Y are chosen independently. The shift is ``(0, 0)`` with the
    matching flag false when nothing on that axis sits inside ``threshold``.
    A group passes every moving rect so the selection keeps its spacing.
    """
    xs: list[float] = []
    ys: list[float] = []
    for x, y, w, h in rects:
        for px, py, pw, ph in peers:
            xs.extend(_axis_deltas(x, w, px, pw))
            ys.extend(_axis_deltas(y, h, py, ph))
    dx = _best_delta(xs, threshold)
    dy = _best_delta(ys, threshold)
    return (
        0.0 if dx is None else dx,
        0.0 if dy is None else dy,
        dx is not None,
        dy is not None,
    )


class DisplayEngine:
    def __init__(self, model: GraphModel, *, local_logic: bool = False) -> None:
        from samdesk_canvas.board.viewer import BoardViewer

        self.model = model
        self.local_logic = bool(local_logic)
        # The viewer of the selected graph's runner; ``None`` on the legacy local board.
        self.viewer: Optional[BoardViewer] = None if self.local_logic else BoardViewer(self)
        self._selected_member_id: Optional[str] = None
        self.minimap = True
        self.zoom = 1.0
        self.pan = [0.0, 0.0]
        self._pointer: Optional[list[float]] = None
        self.cables = CableGraph(graph_path=lambda: self.model.path)
        # Switching a multiplexer cuts cables through the same delete as a
        # ctrl-click: widget, graph model, status line.
        self.cables.host_delink = self.on_delink
        # True while the pointer is over another panel, or a surface one hangs
        # over the board. The canvas panel wires this to the engine.
        self.pointer_elsewhere: Optional[Callable[[list[float]], bool]] = None
        # Last editor-grid pose per hosted node, used to detect an in-progress drag.
        self._last_node_display: dict[str, tuple[float, float]] = {}
        # Hosted tags whose display actually moved while a drag was in progress.
        # Mouse-down alone is not enough: a box select holds the button too.
        self._dragged_nodes: set[str] = set()
        # Shared magnet for a group that settles together. None snaps each node alone.
        self._release_snap: Optional[tuple[float, float, bool, bool]] = None
        self._snap_exclude: set[str] = set()
        self._snap_skip_tags: set[str] = set()
        self._mouse_was_down = False
        self._drag_anchor: Optional[tuple[float, float]] = None
        # Dear PyGui uuid -> ImNodes id. A drag breaks the position match, so
        # the last good map is what locates the border until the node is still.
        self._im_ids: dict[int, int] = {}
        # member_id -> bottom pad that keeps the node's height at round(H1 * zoom).
        self._height_pads: dict[str, _HeightPad] = {}

    def track_pointer(self, pointer) -> None:
        """Cache the viewport pointer so wheel zoom can follow the live cursor."""
        self._pointer = [float(pointer[0]), float(pointer[1])]

    def _viewport_pointer(self) -> list[float]:
        if self._pointer is not None:
            return list(self._pointer)
        try:
            mouse = dpg.get_mouse_pos(local=False)
        except Exception:
            mouse = None
        if mouse is not None and len(mouse) >= 2:
            return [float(mouse[0]), float(mouse[1])]
        return [0.0, 0.0]

    def _item_alias(self, tag) -> str:
        try:
            alias = dpg.get_item_alias(tag)
            if alias:
                return str(alias)
        except Exception:
            pass
        return str(tag)

    def _grid_sample(self, tag) -> Optional[tuple[list[float], list[float]]]:
        """Screen top-left + editor-grid pos for a laid-out node, or None."""
        if not tag or not dpg.does_item_exist(tag):
            return None
        try:
            if not dpg.is_item_shown(tag):
                return None
        except Exception:
            return None
        try:
            screen = dpg.get_item_rect_min(tag)
            grid = dpg.get_item_pos(tag)
        except Exception:
            return None
        if screen is None or grid is None or len(screen) < 2 or len(grid) < 2:
            return None
        return [float(screen[0]), float(screen[1])], [float(grid[0]), float(grid[1])]

    def _anchored_grid_sample(self) -> Optional[tuple[list[float], list[float]]]:
        """Screen↔grid pair from a real node. The probe does not count."""
        for member in self.model.members.values():
            sample = self._grid_sample(member.hosted_tag())
            if sample is not None:
                return sample
        if dpg.does_item_exist(NODE_EDITOR):
            for child in dpg.get_item_children(NODE_EDITOR, slot=1) or []:
                if self._item_alias(child) == REF_NODE:
                    continue
                sample = self._grid_sample(child)
                if sample is not None:
                    return sample
        return None

    def _editor_grid_sample(self) -> Optional[tuple[list[float], list[float]]]:
        """A live screen↔grid pair. Hidden REF_NODE rects are not usable."""
        sample = self._anchored_grid_sample()
        if sample is not None:
            return sample
        return self._grid_sample(REF_NODE)

    def _sync_ref_node(self) -> None:
        """Keep the probe off the minimap while another node can anchor the view.

        ``graph_ref_node`` has an empty title, so its rect is zero-width.
        ImNodes still strokes every minimap node with a 1px outline that is
        not scaled, and that stroke is the white speck. Hide the probe once a
        real node exists; show it again when the board is empty so drop and
        wheel zoom still have a screen↔grid pair.
        """
        if not dpg.does_item_exist(REF_NODE):
            return
        anchor = self._anchored_grid_sample() is not None
        shown = bool(dpg.is_item_shown(REF_NODE))
        if anchor and shown:
            dpg.hide_item(REF_NODE)
        elif not anchor and not shown:
            dpg.show_item(REF_NODE)

    def editor_drop_pos(self) -> list[float]:
        """Map the live pointer to node_editor grid coordinates."""
        mouse = self._viewport_pointer()
        sample = self._editor_grid_sample()
        if sample is not None:
            return screen_to_grid(mouse, sample[0], sample[1])
        try:
            origin = dpg.get_item_rect_min(NODE_EDITOR)
        except Exception:
            origin = None
        if origin is not None and len(origin) >= 2:
            return [mouse[0] - float(origin[0]), mouse[1] - float(origin[1])]
        return mouse

    # --- selection / delete ---

    def delete_selected(self) -> None:
        """Drop the selection. Stop a backend when no remaining member lists it."""
        if not dpg.does_item_exist(NODE_EDITOR):
            return
        try:
            selected_links = list(dpg.get_selected_links(NODE_EDITOR) or [])
        except Exception:
            selected_links = []
        for item in selected_links:
            if self.viewer is not None:
                self.viewer.cut_cable(item)
            else:
                self.cables.on_delink(NODE_EDITOR, item)
        if selected_links:
            self._store_connections()
            self.note(self.cables.last_note)

        try:
            selected = list(dpg.get_selected_nodes(NODE_EDITOR) or [])
        except Exception:
            selected = []
        if not selected:
            return

        to_delete: list[str] = []
        for raw in selected:
            member_id = self._member_id_from_selection(raw)
            if member_id and member_id not in to_delete:
                to_delete.append(member_id)

        self.delete_members(to_delete)

        try:
            dpg.clear_selected_nodes(NODE_EDITOR)
        except Exception:
            pass

    def delete_members(self, member_ids: Iterable[str]) -> list[str]:
        """Remove these members: their BEs, cables, records, and hosted nodes.

        The Delete key's path once the selection is known; also what an agent
        calls. Returns the ids that were on the board and are now gone.
        """
        if self.viewer is not None:
            # ``remove_member``: the runner stops the model and releases its
            # back-ends; the node leaves the board with the design event.
            return self.viewer.remove_members(member_ids)
        removed = []
        for member_id in member_ids:
            member = self.model.members.get(member_id)
            if member is not None and member not in removed:
                removed.append(member)
        if removed:
            removed_ids = {member.member_id for member in removed}
            staying = self._backend_endpoints_for(
                member
                for member_id, member in self.model.members.items()
                if member_id not in removed_ids
            )
            # Each member has its own BE. A BE started before MEMBER_ID was
            # recorded goes only when no remaining member lists its endpoint.
            self._kill_running_backends(
                self._backend_keys_for(removed),
                orphan_endpoints=self._backend_endpoints_for(removed) - staying,
            )
            for member in removed:
                node_tag = hosted_node_tag(member.member_id)
                self.cables.forget_node(node_tag)
                self._store_connections()
                self.model.delete_node(member.member_id)
                destroy_hosted_node(node_tag)
                log.info(
                    "Deleted node %s member_id=%s",
                    member.name,
                    member.member_id,
                )
            self._notify_graph_changed()
        return [member.member_id for member in removed]

    def on_key_press(self, sender, app_data, user_data=None) -> None:
        if app_data not in (dpg.mvKey_Delete, dpg.mvKey_Back):
            return
        # Don't delete nodes while typing in an input.
        try:
            focused = dpg.get_focused_item()
        except Exception:
            focused = None
        if focused is not None:
            try:
                itype = str(dpg.get_item_type(focused))
                if any(
                    token in itype
                    for token in ("InputText", "InputInt", "InputFloat")
                ):
                    return
            except Exception:
                pass
        self.delete_selected()

    # --- Catalog drop ---

    def on_graph_drop(self, sender, app_data, user_data=None) -> None:
        key = str(app_data) if app_data else ""
        module = parse_module_key(key)
        samdesk_name = parse_palette_key(key)
        if module is None and samdesk_name is None:
            return
        display = self.editor_drop_pos()
        world = snap_point_to_unit(
            display_to_world(display, self.zoom, self.pan), self.zoom
        )
        if module is not None:
            self.drop_module(module, (float(world[0]), float(world[1])))
            return
        self.add_node(samdesk_name, position=(float(world[0]), float(world[1])))

    def add_node(
        self,
        name: str,
        *,
        position: tuple[float, float],
        parameters: Optional[Mapping[str, str]] = None,
        nickname: Optional[str] = None,
    ) -> Optional[SamDeskMember]:
        """Host one catalog node at a world position and launch its BE.

        What a catalog drop does once it knows where the pointer is; also what
        an agent calls. Raises ``KeyError`` when the node is not installed.
        A viewer sends ``add_member`` and returns ``None``: the node appears
        with the runner's design event (``viewer.add_node`` returns its id).
        """
        if self.viewer is not None:
            self.viewer.add_node(
                name,
                position=(float(position[0]), float(position[1])),
                parameters=parameters,
                nickname=nickname,
            )
            return None
        member = self.model.add_samdesk_node(
            name,
            position=(float(position[0]), float(position[1])),
            parameters=parameters,
            nickname=nickname,
        )
        self._maybe_launch_backend(member)
        member.open_on_graph(parent=NODE_EDITOR)
        # The node theme is created at 1×. Scale it before the board measures,
        # or a drop while zoomed lays out against full-size item gaps.
        apply_theme_zoom(self.zoom)
        self.apply_member_view(member)
        self.cables.apply_zoom_hooks(self.zoom)
        self._notify_graph_changed()
        return member

    # --- modules ---

    def make_module(self) -> Optional[Path]:
        """Save the selected nodes, their live parameters, and their cables as a module."""
        member_ids = self._selected_member_ids()
        if not member_ids:
            self.note("select nodes to make a module")
            return None
        self.sync_members()
        self._store_connections()
        for member_id in member_ids:
            member = self.model.members[member_id]
            values = member.read_live_parameters()
            if values:
                member.set_parameters(values)
        path = save_module(next_module_name(), self.model.module_document(member_ids))
        self.note(f"module {path.stem} saved")
        return path

    def drop_module(self, path: Path, origin: tuple[float, float]) -> None:
        """Host a saved module's nodes at ``origin`` and seat its cables."""
        try:
            document = read_module(path)
        except GraphError as exc:
            self.note(str(exc))
            return
        if self.viewer is not None:
            self.viewer.drop_module(document, origin)
            return
        members, cables = self.model.add_module(document, origin)
        launched: set[BackendKey] = set()
        for member in members:
            self._maybe_launch_backend(member, launched=launched)
            member.open_on_graph(parent=NODE_EDITOR)
        apply_theme_zoom(self.zoom)
        for member in members:
            self.apply_member_view(member)
        self.cables.apply_zoom_hooks(self.zoom)
        self.cables.restore_connections(cables)
        self._store_connections()
        self._notify_graph_changed()

    def _backend_endpoints_for(self, members: Iterable[SamDeskMember]) -> set[str]:
        """FeSpec.backends listed on graph members, not on chrome panels."""
        endpoints: set[str] = set()
        for member in members:
            spec = member.spec
            if spec is None:
                continue
            endpoints.update(str(ep) for ep in (spec.backends or ()) if ep)
        return endpoints

    def _backend_keys_for(self, members: Iterable[SamDeskMember]) -> set[BackendKey]:
        """``(endpoint, member_id)`` for every BE these members run."""
        keys: set[BackendKey] = set()
        for member in members:
            spec = member.spec
            if spec is None:
                continue
            keys.update((str(ep), member.member_id) for ep in (spec.backends or ()) if ep)
        return keys

    @staticmethod
    def _running_key(entry: dict[str, str]) -> BackendKey:
        """``(endpoint, MEMBER_ID)`` of a ``list_running`` row; ``""`` member when unrecorded."""
        from samdesk_contracts.parameters import coerce_parameters

        endpoint = (entry.get("node_endpoint") or "").strip()
        try:
            member = str(coerce_parameters(entry.get("parameters")).get("MEMBER_ID") or "")
        except Exception:
            member = ""
        return endpoint, member.strip()

    @staticmethod
    def _backend_parameters(member: SamDeskMember) -> dict[str, str]:
        """What a BE launched for ``member`` starts with, ``MEMBER_ID`` included."""
        spec = member.spec
        parameters = dict(spec.backend_parameters or {}) if spec is not None else {}
        parameters["MEMBER_ID"] = member.member_id
        return parameters

    def _backend_launches(
        self, members: Iterable[SamDeskMember]
    ) -> dict[BackendKey, dict[str, str]]:
        """``(endpoint, member_id)`` -> launch parameters, as ``host_all_members``
        would send them. Each member runs its own BE."""
        plan: dict[BackendKey, dict[str, str]] = {}
        for member in members:
            spec = member.spec
            if spec is None:
                continue
            for endpoint in spec.backends or ():
                if endpoint:
                    plan[(str(endpoint), member.member_id)] = self._backend_parameters(member)
        return plan

    def _reusable_backends(
        self, outgoing: set[BackendKey], wanted: dict[BackendKey, dict[str, str]]
    ) -> set[BackendKey]:
        """Outgoing BEs the incoming graph can keep.

        Kept only when the incoming graph lists the endpoint and the running
        process was launched with the parameters it would be launched with now.
        Anything unknowable (Redis or the Supervisor down, no recorded
        parameters) is not kept, so a graph switch falls back to kill + launch.
        """
        candidates = outgoing & set(wanted)
        if not candidates:
            return set()
        try:
            from samdesk_contracts import SupervisorClient
            from samdesk_contracts.parameters import coerce_parameters

            client = SupervisorClient()
            if not client.redis_ok() or not client.backend_ok():
                return set()
            running = client.list_running()
        except Exception:
            log.exception("Could not read running BEs on graph switch")
            return set()
        keep: set[BackendKey] = set()
        for key in candidates:
            want = coerce_parameters(wanted[key])
            for entry in running:
                if self._running_key(entry) != key:
                    continue
                if coerce_parameters(entry.get("parameters")) == want:
                    keep.add(key)
                    log.info(
                        "Keeping running BE %s member_id=%s across the graph switch", *key
                    )
                    break
        return keep

    def _runner_owns_open_graph(self) -> bool:
        """True when the open graph is in the running set (``RUNNER:GRAPHS``).

        A graph runner then owns the graph's back-ends (runner.md, "Back-end
        requests"): the view switching away must not stop them. No graph name,
        or a Redis that cannot be read, is not owned (the old rule applies).
        """
        name = Path(str(self.model.path or "")).stem
        if not name:
            return False
        try:
            from samdesk_contracts import SupervisorClient
            from samdesk_ui.hosted_model import runner_owns_graph

            client = SupervisorClient()
            return runner_owns_graph(getattr(client, "redis", None), name)
        except Exception:
            log.exception("Could not read the running set on graph switch")
            return False

    def _kill_running_backends(
        self,
        keys: set[BackendKey],
        *,
        orphan_endpoints: set[str] | frozenset[str] = frozenset(),
    ) -> set[BackendKey]:
        """Queue KILLREQUEST for running BEs whose ``(endpoint, member)`` is in ``keys``.

        A row with no recorded ``MEMBER_ID`` (launched by hand, or before the
        canvas recorded it) is killed when its endpoint is in
        ``orphan_endpoints``. Fire-and-forget: the old process may still appear
        in ``list_running`` when the next launch goes out. Returns the keys
        asked to die so the caller can force-relaunch those only. Redis or the
        Supervisor being down is logged and ignored.
        """
        if not keys and not orphan_endpoints:
            return set()
        killed: set[BackendKey] = set()
        try:
            from samdesk_contracts import SupervisorClient

            client = SupervisorClient()
            if not client.redis_ok():
                log.warning(
                    "Skip BE kill on graph switch: Redis not reachable at %s",
                    client.redis_url,
                )
                return set()
            if not client.backend_ok():
                log.warning(
                    "Skip BE kill on graph switch: no Supervisor alive on this Redis"
                )
                return set()
            for entry in client.list_running():
                key = self._running_key(entry)
                endpoint, member = key
                unique_id = (entry.get("unique_id") or "").strip()
                if not endpoint or not unique_id:
                    continue
                if key not in keys and not (not member and endpoint in orphan_endpoints):
                    continue
                entry_id = client.kill_node(endpoint, unique_id)
                killed.add(key)
                log.info(
                    "KILLREQUEST %s unique_id=%s -> %s",
                    endpoint,
                    unique_id,
                    entry_id,
                )
        except Exception:
            log.exception("BE kill on graph switch failed; continuing load")
        return killed

    def _maybe_launch_backend(
        self,
        member: Optional[SamDeskMember],
        *,
        force_relaunch: frozenset[BackendKey] | set[BackendKey] | None = None,
        launched: set[BackendKey] | None = None,
    ) -> None:
        """XADD LAUNCHREQUEST for each BE the hosted FeSpec lists.

        The spec is the member's own — built around its graph parameters — so
        ``backend_parameters`` is whatever subset that node wants its BE to
        start with. ``MEMBER_ID`` is always the graph member id so a WORK
        input BE can subscribe to ``WORK:<member_id>``.

        Each member runs its own BE, keyed ``(endpoint, member_id)``: a second
        member of one type gets a second process, and a re-added node (new
        member id) gets a fresh one even while the old one is still exiting.
        Keys in ``force_relaunch`` are launched even if ``list_running`` still
        shows them (async kill after a graph switch).
        """
        if member is None:
            return
        spec = member.spec
        endpoints = tuple(spec.backends) if spec is not None else ()
        if not endpoints:
            return
        node_name = spec.name
        parameters = self._backend_parameters(member)
        force = frozenset(force_relaunch or ())
        launched_now = launched if launched is not None else set()
        try:
            from samdesk_contracts import SupervisorClient

            client = SupervisorClient()
            if not client.redis_ok():
                log.warning(
                    "Skip BE launch for %s: Redis not reachable at %s",
                    node_name,
                    client.redis_url,
                )
                return
            if not client.backend_ok():
                log.warning(
                    "Skip BE launch for %s: no Supervisor alive on this Redis "
                    "(the Engine starts it on launch; use Supervisor panel start be)",
                    node_name,
                )
                return
            already = {self._running_key(entry) for entry in client.list_running()}
            for endpoint in endpoints:
                key = (str(endpoint), member.member_id)
                if key in launched_now:
                    log.info(
                        "BE %s member_id=%s already requested this pass; skip LAUNCHREQUEST",
                        *key,
                    )
                    continue
                if key in already and key not in force:
                    log.info("BE %s member_id=%s already alive; skip LAUNCHREQUEST", *key)
                    continue
                entry_id = client.launch_node(endpoint, parameters=parameters)
                launched_now.add(key)
                log.info("LAUNCHREQUEST %s member_id=%s -> %s", endpoint, member.member_id, entry_id)
        except Exception:
            log.exception("BE launch failed for SamDesk node %s", node_name)

    # --- SamDesk node hosting ---

    def host_member(self, member: SamDeskMember) -> None:
        member.open_on_graph(parent=NODE_EDITOR)
        self.apply_member_view(member)

    def host_all_members(
        self, *, force_relaunch: frozenset[BackendKey] | set[BackendKey] | None = None
    ) -> None:
        """Host each of the graph's FEs and start the BEs their FeSpecs list.

        A viewer views the open graph's runner instead (boot: ``graphs/CURRENT``).
        """
        if self.viewer is not None:
            name = Path(str(self.model.path or "")).stem
            try:
                self.viewer.view(name, Path(self.model.path))
            except Exception as exc:  # noqa: BLE001 - a bad name must not stop the boot
                log.warning("Cannot view %s: %s", self.model.path, exc)
                self.viewer.view_nothing()
            return
        force = frozenset(force_relaunch or ())
        launched: set[BackendKey] = set()
        for member in self.model.members.values():
            self.host_member(member)
            self._maybe_launch_backend(
                member, force_relaunch=force, launched=launched
            )
        apply_theme_zoom(self.zoom)
        self.cables.apply_zoom_hooks(self.zoom)
        seated = self.cables.restore_connections(self.model.connections)
        if seated:
            log.info("Seated %s saved cable(s)", seated)
        self._sync_ref_node()

    def sync_members(self) -> None:
        """Sync node positions into the model and refresh selection chrome."""
        self._sync_ref_node()
        hosted: list[SamDeskMember] = []
        for member in list(self.model.members.values()):
            if member.is_hosted():
                hosted.append(member)
            elif dpg.does_item_exist(member.hosted_tag()):
                # Stale binding — re-attach or destroy.
                member._node_tag = member.hosted_tag()
                hosted.append(member)
        try:
            self._arm_release_snap(hosted)
            for member in hosted:
                self._sync_member_world_position(member)
        finally:
            self._release_snap = None
            self._snap_exclude = set()
            self._snap_skip_tags = set()

        self._extend_drag_selection()
        self._draw_selection_rings()
        self._sync_canvas_selection()

    def select_member(self, member_id: str) -> None:
        """Select one hosted node the way a click on its title would, for Delete."""
        if member_id not in self.model.members:
            return
        node_select.replace_node_selection(NODE_EDITOR, [hosted_node_tag(member_id)])

    def select_in_rect(self, corner_a, corner_b, *, union_current: bool = False) -> None:
        """Select every hosted node whose screen rect meets the box, and their cables.

        ``union_current`` keeps nodes ImNodes already selected (its own box
        result from the frame that just ended) and adds any the rect still
        covers. Cables that touch a selected node are selected too.
        """
        rects = self._hosted_screen_rects()
        hits = node_select.nodes_in_box(rects, node_select.normalize_box(corner_a, corner_b))
        if union_current:
            current = self._selected_node_ids()
            known = set(rects)
            hits.extend(tag for tag in current if tag in known and tag not in hits)
        node_select.replace_node_selection(NODE_EDITOR, hits)

    def _selected_node_ids(self) -> list[str]:
        return [hosted_node_tag(mid) for mid in self._selected_member_ids()]

    def _selected_member_ids(self) -> list[str]:
        try:
            selected = list(dpg.get_selected_nodes(NODE_EDITOR) or [])
        except Exception:
            return []
        ids: list[str] = []
        for raw in selected:
            member_id = self._member_id_from_selection(raw)
            if member_id:
                ids.append(member_id)
        return ids

    def _hosted_screen_rects(self) -> dict[str, node_select.Rect]:
        rects: dict[str, node_select.Rect] = {}
        for member in self.model.members.values():
            tag = member.hosted_tag()
            rect = hit_test.screen_rect(hit_test.item_state(tag))
            if rect is not None:
                rects[tag] = rect
        return rects

    def _board_press_kind(self, pointer) -> str:
        """``node`` when the press is on a hosted node, ``board`` on empty canvas."""
        for member in self.model.members.values():
            if member.is_hosted() and hit_test.pointer_over(member.hosted_tag(), pointer):
                return "node"
        if hit_test.pointer_inside(EDITOR_HOST_TAG, pointer):
            return "board"
        return ""

    def _extend_drag_selection(self) -> None:
        """A box dragged on empty canvas selects every node it covers.

        ImNodes already selects nodes the box overlaps. This adds any it
        missed and, once two or more nodes are selected, every cable on them.
        """
        try:
            down = bool(dpg.is_mouse_button_down(dpg.mvMouseButton_Left))
        except Exception:
            down = False
        pos = tuple(self._viewport_pointer())
        if down and not self._mouse_was_down:
            self._drag_anchor = pos if self._board_press_kind(pos) == "board" else None
        elif not down and self._mouse_was_down and self._drag_anchor is not None:
            anchor = self._drag_anchor
            self._drag_anchor = None
            if (
                abs(pos[0] - anchor[0]) >= BOX_DRAG_PX
                or abs(pos[1] - anchor[1]) >= BOX_DRAG_PX
            ):
                self.select_in_rect(anchor, pos, union_current=True)
        elif not down:
            self._drag_anchor = None
        self._mouse_was_down = down
        node_select.select_cables_for_nodes(NODE_EDITOR)

    def _draw_selection_rings(self) -> None:
        """Signal outline on the border ImNodes is about to draw.

        The outline is a viewport drawlist, in front of every window, so it
        is clipped to the board — a node parked under a side panel must not
        leave its outline on that panel. Item rects lag a drag by a frame;
        the ImNodes origin was committed after the previous draw and is where
        this frame places the node.
        """
        if not dpg.does_item_exist(SELECTION_LAYER):
            dpg.add_viewport_drawlist(tag=SELECTION_LAYER, front=True)
        else:
            dpg.delete_item(SELECTION_LAYER, children_only=True)
        if dpg.does_item_exist(NODE_EDITOR):
            node_select.refresh_node_ids(NODE_EDITOR, self._im_ids)
        board = hit_test.screen_rect(hit_test.item_state(EDITOR_HOST_TAG))
        if board is None:
            return
        clip = node_select.inset_rect(board, RING_THICKNESS / 2.0)
        if clip is None:
            return
        color = (SIGNAL[0], SIGNAL[1], SIGNAL[2], 220)
        for tag in self._selected_node_ids():
            rect = node_select.border_rect(tag, self._im_ids)
            if rect is None:
                continue
            outline = node_select.expand_rect(rect, RING_PAD)
            if node_select.rect_contains(clip, outline):
                dpg.draw_rectangle(
                    (outline[0], outline[1]),
                    (outline[2], outline[3]),
                    color=color,
                    thickness=RING_THICKNESS,
                    parent=SELECTION_LAYER,
                )
                continue
            for start, end in node_select.ring_segments(rect, clip, RING_PAD):
                dpg.draw_line(
                    start,
                    end,
                    color=color,
                    thickness=RING_THICKNESS,
                    parent=SELECTION_LAYER,
                )

    def member_screen_rect(self, member_id: str) -> Optional[node_select.Rect]:
        """Viewport rect of a hosted node's border, or None before it is laid out."""
        member = self.model.members.get(member_id)
        if member is None:
            return None
        return node_select.border_rect(member.hosted_tag(), self._im_ids)

    # --- agent operations (the MCP server, through Engine.call_on_frame) ---

    def connect(self, pin_a: str, pin_b: str) -> tuple[bool, str]:
        """Cable two pins by tag, the way a drag between them does.

        Returns ``(linked, note)``; ``note`` is the status line the drag would
        have shown (``linked  a.out  →  b.in`` or ``blocked — …``).
        """
        if self.viewer is not None:
            note = self.viewer.connect_pins((pin_a, pin_b))
            self.cables.last_note = note
            return note.startswith(("linked", "already linked")), note
        self.on_link(NODE_EDITOR, (pin_a, pin_b))
        note = str(self.cables.last_note or "")
        return note.startswith(("linked", "already linked")), note

    def disconnect(self, src_pin: str, dst_pin: str) -> bool:
        """Cut the cable from ``src_pin`` to ``dst_pin``. False when there is none."""
        for item, link in list(self.cables.links.items()):
            if str(link.src) == str(src_pin) and str(link.dst) == str(dst_pin):
                self.on_delink(NODE_EDITOR, item)
                return True
        return False

    def rename_member(self, member_id: str, nickname: str) -> str:
        """Set a member's nickname. It is stored on the graph and not drawn."""
        member = self.model.members[member_id]
        return member.set_nickname(nickname)

    def move_members(self, positions: Mapping[str, tuple[float, float]]) -> None:
        """Place members at world positions (snapped to the pixel grid)."""
        for member_id, position in positions.items():
            member = self.model.members.get(member_id)
            if member is None:
                continue
            world = snap_point_to_unit(
                [float(position[0]), float(position[1])], self.zoom
            )
            member.position = [float(world[0]), float(world[1])]
            self.apply_member_view(member)
            if self.viewer is not None:
                self.viewer.place(member)
        self.cables.apply_zoom_hooks(self.zoom)

    def set_member_parameters(
        self, member_id: str, values: Mapping[str, str]
    ) -> dict[str, str]:
        """Merge ``values`` into a member's graph parameters and rebuild its FE.

        A node takes its parameters when it is built, so the node is hosted
        again around the merged values, as it would be on the next graph load:
        same member id, position, nickname, and cables. Values the operator
        typed and has not saved yet are kept (they are read first). A BE whose
        launch parameters changed is stopped and launched again. Returns the
        member's parameters afterwards.
        """
        if self.viewer is not None:
            return self.viewer.set_parameters(member_id, values)
        member = self.model.members[member_id]
        merged = dict(member.parameters)
        merged.update(member.read_live_parameters())
        merged.update({str(k): str(v) for k, v in values.items()})
        spec = get_fe_spec(member.name, parameters=merged)
        if spec is None:
            raise KeyError(f"Unknown SamDesk FE node: {member.name}")
        before = self._backend_parameters(member)
        node_tag = member.hosted_tag()
        prefix = f"{node_tag}::"
        self._store_connections()
        cables = [
            dict(conn)
            for conn in self.model.connections
            if member_id in (conn["src"]["member_id"], conn["dst"]["member_id"])
        ]
        # Cables first, while the pins still exist (see ``CableGraph.reset``).
        self.cables.forget_node(node_tag)
        self.cables.hooks.pop(node_tag, None)
        for key in [k for k in self.cables.hooks if str(k).startswith(prefix)]:
            self.cables.hooks.pop(key, None)
        member.destroy_node()
        self._height_pads.pop(member_id, None)
        member.spec = spec
        member.set_parameters(merged)
        member.open_on_graph(parent=NODE_EDITOR)
        apply_theme_zoom(self.zoom)
        self.apply_member_view(member)
        self.cables.apply_zoom_hooks(self.zoom)
        self.cables.restore_connections(cables)
        self._store_connections()
        if spec.backends and self._backend_parameters(member) != before:
            keys = self._backend_keys_for([member])
            self._maybe_launch_backend(
                member, force_relaunch=self._kill_running_backends(keys)
            )
        return dict(member.parameters)

    def new_graph(self, path: Path) -> None:
        """Create an empty graph file at ``path`` and open it.

        Raises ``GraphError`` when the file exists; the open graph is intact then.
        A viewer sends ``lifecycle start`` with ``create`` (the Supervisor
        writes the file) and views the graph once it is started.
        """
        if self.viewer is not None:
            self.viewer.new_graph(Path(path))
            return
        self.load_graph(write_empty_graph(path))

    # --- graph file operations (driven by the file explorer) ---

    def _notify_graph_changed(self) -> None:
        pubsub.publish(
            pubsub.CANVAS_GRAPH,
            {
                "path": str(self.model.path),
                "members": str(len(self.model.members)),
                "connections": str(len(self.model.connections)),
            },
        )

    def graph_path(self) -> Path:
        return self.model.path

    def graph_choices(self) -> list[Path]:
        """Graphs offered in the bar: the graphs directory plus the open file."""
        choices = available_graphs()
        current = self.model.path
        if current not in choices:
            choices.append(current)
        return choices

    def load_graph(self, path: Path) -> None:
        """Open another graph: validate, swap the board, launch the BEs it needs.

        ``GraphError`` propagates so the bar can show why a file was refused;
        the open graph is still intact when it does.

        Back-ends stay up across a switch. A running BE is kept when the
        incoming graph has the same member on the same endpoint and would
        launch it with the same parameters (it listens on
        ``WORK:<MEMBER_ID>``). Only the rest are killed and relaunched.

        Order matters: while old pins still exist, delete live cable widgets and
        their themes; kill outgoing member backends; then tear down frontends,
        seat the new graph, and LAUNCHREQUEST even if a just-killed endpoint is
        still listed in ``list_running``.
        """
        candidate = Path(path)
        if self.viewer is not None:
            # Opening a graph is a human lifecycle action: start it, then view it.
            self.viewer.open_graph(candidate)
            return
        # Validate and build before tearing cables or the board so refusal
        # leaves both intact.
        prepared = self.model.prepare(candidate)

        outgoing = self._backend_keys_for(self.model.members.values())
        wanted = self._backend_launches(prepared.members.values())
        orphans = self._backend_endpoints_for(self.model.members.values())
        if outgoing and self._runner_owns_open_graph():
            # A graph runner owns these back-ends (it ``ensure``d them, or
            # adopted the ones this canvas launched). Showing another graph
            # must not stop them: a factory's follow-up would die with them
            # (#458, #502). Only a lifecycle ``stop`` stops them.
            log.info(
                "Graph %s runs in a graph runner; its back-ends stay up across the switch",
                Path(self.model.path).stem,
            )
            keep, orphans = set(outgoing), set()
        else:
            keep = self._reusable_backends(outgoing, wanted)
        self.cables.reset()
        force_relaunch = self._kill_running_backends(
            outgoing - keep,
            orphan_endpoints=orphans,
        )
        self.model.load_from(candidate, prepared=prepared)
        remember_last_graph(self.model.path)
        self.host_all_members(force_relaunch=force_relaunch)
        self._notify_graph_changed()

    def _prepare_save(self) -> None:
        """Pull positions, live parameters, and cables into the model."""
        self.sync_members()
        self.model.capture_parameters()
        self._store_connections()

    def view_graph(self, graph: str, path: Optional[Path] = None) -> None:
        """Show ``graph``'s runner. Sends nothing; nothing starts or stops (viewer only)."""
        if self.viewer is None:
            self.load_graph(Path(path) if path else graph_path_for_name(graph))
            return
        self.viewer.view(graph, Path(path) if path else None)

    def viewed_graph(self) -> str:
        """The viewed graph's name (the open graph's file stem on the local board)."""
        if self.viewer is not None:
            return self.viewer.graph
        return Path(str(self.model.path or "")).stem

    def save_graph(self) -> None:
        """Write the open graph, including live parameters and cables.

        A viewer sends ``save``: the runner captures the models' parameters
        and writes its file.
        """
        if self.viewer is not None:
            self.viewer.save()
            return
        self._prepare_save()
        self.model.save()
        self._notify_graph_changed()

    def save_graph_as(self, path: Path) -> None:
        if self.viewer is not None:
            self.viewer.save_as(Path(path))
            return
        self._prepare_save()
        self.model.save_as(path)
        remember_last_graph(self.model.path)
        self._notify_graph_changed()

    def delete_graph(self) -> None:
        """Delete the open graph's file, then fall back to another one.

        The fallback is the first other graph that loads. The swap happens
        first and the file is deleted only once it succeeded, so a fallback
        that fails leaves the deleted graph open and its file in place (and
        nothing autosaves it back). With nothing to fall back to the board is
        cleared, and the model keeps pointing at the deleted path so a later
        Save recreates it.
        """
        doomed = self.model.path
        if self.viewer is not None:

            def next_graph() -> Optional[Path]:
                for other in available_graphs():
                    if other != doomed and is_graph_file(other):
                        return other
                return None

            self.viewer.delete_graph(next_graph)
            return
        refused: Optional[GraphError] = None
        for fallback in available_graphs():
            if fallback == doomed or not is_graph_file(fallback):
                continue
            try:
                self.load_graph(fallback)
            except GraphError as exc:
                log.warning("Fallback graph %s not usable: %s", fallback.name, exc)
                refused = refused or exc
                continue
            self.model.delete_file(doomed)
            # load_graph announced the swap while the old file was still listed.
            self._notify_graph_changed()
            return
        if refused is not None:
            raise GraphError(f"{doomed.name} not deleted: {refused}")
        self.model.delete_file()
        outgoing_keys = self._backend_keys_for(self.model.members.values())
        outgoing = self._backend_endpoints_for(self.model.members.values())
        self.cables.reset()
        self._kill_running_backends(outgoing_keys, orphan_endpoints=outgoing)
        self.model.close_all()
        self._notify_graph_changed()

    def _store_connections(self) -> None:
        """Copy live cables into the graph document (disk write is the caller's)."""
        self.model.connections = self.cables.export_connections()

    def _sync_canvas_selection(self) -> None:
        """Publish ``CANVAS:SELECTED`` when a hosted node becomes the selection."""
        if not dpg.does_item_exist(NODE_EDITOR):
            return
        try:
            selected = list(dpg.get_selected_nodes(NODE_EDITOR) or [])
        except Exception:
            selected = []
        member_id: Optional[str] = None
        for raw in selected:
            parsed = self._member_id_from_selection(raw)
            if parsed:
                member_id = parsed
                break
        if member_id == self._selected_member_id:
            return
        self._selected_member_id = member_id
        if member_id is not None:
            self._publish_selected(member_id)

    def _publish_selected(self, member_id: str) -> None:
        member = self.model.members[member_id]
        pubsub.publish(
            pubsub.CANVAS_SELECTED,
            {
                "member_id": member_id,
                "name": member.name,
                "backends": ",".join(str(ep) for ep in (member.spec.backends or ()) if ep),
            },
        )

    def _member_id_from_selection(self, raw) -> Optional[str]:
        """Map a node-editor selection to a hosted member.

        ``get_selected_nodes`` returns the numeric item id. Hosted nodes are
        addressed by their ``samdesk::`` alias, so the id has to be resolved
        before it can open that node's log.
        """
        tag = self._item_alias(raw)
        if tag == REF_NODE:
            return None
        member_id = member_id_from_hosted_tag(tag)
        if member_id and member_id in self.model.members:
            return member_id
        return None

    def notify_member_clicked(self, member_id: str) -> None:
        """Select a board member by id: same ``CANVAS:SELECTED`` as a node_editor click."""
        if member_id not in self.model.members:
            return
        self._selected_member_id = member_id
        self._publish_selected(member_id)

    def toggle_minimap(self) -> None:
        self.minimap = not self.minimap
        if dpg.does_item_exist(NODE_EDITOR):
            dpg.configure_item(NODE_EDITOR, minimap=self.minimap)

    # --- cables / zoom ---

    def bind(self) -> None:
        bind_graph(self.cables)
        self.cables.ensure_themes()

    def shutdown_bus(self) -> None:
        if self.viewer is not None:
            self.viewer.shutdown()
        bind_graph(None)
        self.cables.reset()

    def note(self, text: str) -> None:
        self.cables.last_note = text
        pubsub.publish(pubsub.STATUS, {"text": text, "tone": pubsub.TONE_NOTE})

    def on_link(self, sender, app_data, user_data=None) -> None:
        if self.viewer is not None:
            # ``connect``: the cable appears with the runner's design event.
            self.note(self.viewer.connect_pins(app_data))
            return
        note = self.cables.on_link(sender, app_data)
        self._store_connections()
        if note:
            self.note(note)

    def on_delink(self, sender, app_data, user_data=None) -> None:
        if self.viewer is not None:
            self.note(self.viewer.cut_cable(app_data))
            return
        note = self.cables.on_delink(sender, app_data)
        self._store_connections()
        self.note(note)

    def clear_cables(self) -> None:
        if self.viewer is not None:
            for item in list(self.cables.links):
                self.viewer.cut_cable(item)
            self.note("cutting every cable")
            return
        self.note(self.cables.clear_links())
        self._store_connections()

    def on_wheel(self, sender, app_data, user_data=None) -> None:
        try:
            if self._canvas_hovered():
                self.zoom_by(float(app_data or 0))
            self._clamp_scroll()
        except Exception:
            log.exception("zoom failed")
            self.note("error — zoom failed  (see logs)")

    def _canvas_hovered(self) -> bool:
        """Wheel zoom only while the cursor is on empty canvas.

        Hover lands on the inner log or list, not on the pane or node that
        owns it, so a wheel notch there used to zoom the whole graph. Those
        surfaces keep the wheel and scroll themselves. A combo list is an
        ImGui popup, not a child of its node — ``claims_wheel`` is the scroll
        box that catches it. Other panels, and what they hang over the board
        (the graph list), come from ``pointer_elsewhere``.
        """
        pointer = self._viewport_pointer()
        if claims_wheel(pointer):
            return False
        elsewhere = self.pointer_elsewhere
        if elsewhere is not None and elsewhere(pointer):
            return False
        for member in self.model.members.values():
            if hit_test.pointer_over(member.hosted_tag(), pointer):
                return False
        for tag in (NODE_EDITOR, EDITOR_HOST_TAG):
            if hit_test.pointer_inside(tag, pointer) or hit_test.is_hovered(tag):
                return True
        return False

    def zoom_by(self, wheel_delta: float, origin=None) -> None:
        old = self.zoom
        new = zoom_after_wheel(old, wheel_delta)
        if abs(new - old) < 1e-6:
            return
        if origin is None:
            origin = self.editor_drop_pos()
        self.set_view(new, pan_after_zoom(self.pan, old, new, origin))
        self.note(f"zoom {new:.0%}")

    def set_view(self, zoom: float, pan) -> None:
        """Show the graph at ``zoom`` with the view offset ``pan`` (screen pixels)."""
        self.pan = [float(pan[0]), float(pan[1])]
        self.zoom = float(zoom)
        self.cables.zoom = self.zoom
        apply_theme_zoom(self.zoom)
        for member in self.model.members.values():
            self.apply_member_view(member)
        self.cables.apply_zoom_hooks(self.zoom)

    def member_world_size(self, member: SamDeskMember) -> tuple[float, float]:
        """A node's border size in world units: measured once laid out, else
        its content box plus room for the title bar and padding."""
        rect = self.member_screen_rect(member.member_id)
        zoom = abs(float(self.zoom)) or 1.0
        if rect is not None:
            return (rect[2] - rect[0]) / zoom, (rect[3] - rect[1]) / zoom
        width, height = _member_size(member)
        return width + 24.0, height + 64.0

    def graph_world_bounds(self) -> Optional[tuple[float, float, float, float]]:
        """World rect around every member (left, top, right, bottom), or None when empty."""
        boxes = []
        for member in self.model.members.values():
            width, height = self.member_world_size(member)
            x, y = float(member.position[0]), float(member.position[1])
            boxes.append((x, y, x + width, y + height))
        if not boxes:
            return None
        return (
            min(b[0] for b in boxes),
            min(b[1] for b in boxes),
            max(b[2] for b in boxes),
            max(b[3] for b in boxes),
        )

    def view_offset(self) -> Optional[tuple[float, float]]:
        """Screen position of editor-grid ``(0, 0)``, from a laid-out node.

        It includes the node editor's own (middle-drag) pan, which Dear PyGui
        does not expose. None while no node has been drawn.
        """
        for member in self.model.members.values():
            rect = self.member_screen_rect(member.member_id)
            read = self._read_member_display(member)
            if rect is None or read is None:
                continue
            return rect[0] - read[1][0], rect[1] - read[1][1]
        return None

    def fit_view(self, margin: float = 48.0) -> bool:
        """Zoom out (never in past 100%) and pan so the whole graph is on the board.

        False when there is nothing to fit or the board is not laid out yet.
        """
        bounds = self.graph_world_bounds()
        board = hit_test.screen_rect(hit_test.item_state(EDITOR_HOST_TAG))
        offset = self.view_offset()
        if bounds is None or board is None or offset is None:
            return False
        graph_w = max(1.0, bounds[2] - bounds[0])
        graph_h = max(1.0, bounds[3] - bounds[1])
        avail_w = max(1.0, (board[2] - board[0]) - 2 * margin)
        avail_h = max(1.0, (board[3] - board[1]) - 2 * margin)
        zoom = max(ZOOM_MIN, min(1.0, avail_w / graph_w, avail_h / graph_h))
        pan = (
            board[0] + margin - offset[0] - bounds[0] * zoom,
            board[1] + margin - offset[1] - bounds[1] * zoom,
        )
        self.set_view(zoom, pan)
        return True

    def board_screen_rect(self) -> Optional[node_select.Rect]:
        """Viewport rect of the board (the editor's slot), or None before layout."""
        return hit_test.screen_rect(hit_test.item_state(EDITOR_HOST_TAG))

    def graphs_home(self) -> Path:
        """The directory graphs are listed from and saved into by name."""
        return graphs_dir()

    def graph_path_for(self, name: str) -> Path:
        """``<graphs home>/<name>.json`` for a typed-in graph name."""
        return graph_path_for_name(name)

    def apply_member_view(self, member: SamDeskMember) -> None:
        """Place and size a hosted node from its canonical world rect."""
        tag = member.hosted_tag()
        if dpg.does_item_exist(tag):
            try:
                dpg.set_item_pos(
                    tag, world_to_display(member.position, self.zoom, self.pan)
                )
            except Exception:
                pass
        self._scale_member_content(member)
        font = node_font_tag(self.zoom)
        if font and dpg.does_item_exist(tag):
            bind_font_tree(tag, font)
        self._ensure_bottom_pad(member)

    def _scale_member_content(self, member: SamDeskMember) -> None:
        content = member.content_tag()
        if not dpg.does_item_exist(content):
            return
        dpg.configure_item(
            content,
            width=scaled_span(member.position[0], member.width, self.zoom, self.pan[0]),
            height=scaled_span(
                member.position[1], member.height, self.zoom, self.pan[1]
            ),
        )

    def _node_move_in_progress(self, tag, display) -> bool:
        """True while the node editor is still dragging this node.

        ``dpg.node`` is not reliably ``is_item_active`` during an editor drag —
        the editor owns the pointer. Writing a snapped pose back in that window
        fights Dear PyGui and the node jitters between the two positions.
        """
        return self._pointer_drag(tag, display, commit=True)

    def _pointer_drag(self, tag, display, *, commit: bool) -> bool:
        display_xy = (float(display[0]), float(display[1]))
        key = str(tag)
        prev = self._last_node_display.get(key)
        if commit:
            self._last_node_display[key] = display_xy
        if prev is not None and (
            abs(display_xy[0] - prev[0]) > 0.5
            or abs(display_xy[1] - prev[1]) > 0.5
        ):
            return True
        try:
            if dpg.is_item_active(tag):
                return True
        except Exception:
            pass
        try:
            return bool(dpg.is_mouse_button_down(dpg.mvMouseButton_Left))
        except Exception:
            return False

    def _read_member_display(self, member) -> Optional[tuple[str, tuple[float, float]]]:
        tag = member._node_tag or member.hosted_tag()
        if not dpg.does_item_exist(tag):
            return None
        try:
            display = dpg.get_item_pos(tag)
        except Exception:
            return None
        if display is None or len(display) < 2:
            return None
        return str(tag), (float(display[0]), float(display[1]))

    def _member_key(self, member) -> str:
        tag = getattr(member, "_node_tag", None)
        if tag:
            return str(tag)
        hosted = getattr(member, "hosted_tag", None)
        if callable(hosted):
            return str(hosted())
        return ""

    def _peer_rects(self, member) -> list[_SnapRect]:
        """Stationary nodes this one may magnetize to. The mover is not a peer."""
        members = getattr(self.model, "members", None)
        if not isinstance(members, dict):
            return []
        rects: list[_SnapRect] = []
        for other in members.values():
            if other is member:
                continue
            member_id = getattr(other, "member_id", None)
            if member_id is not None and str(member_id) in self._snap_exclude:
                continue
            key = self._member_key(other)
            if key and key in self._snap_skip_tags:
                continue
            pos = getattr(other, "position", None)
            if not isinstance(pos, (list, tuple)) or len(pos) < 2:
                continue
            try:
                origin = (float(pos[0]), float(pos[1]))
            except (TypeError, ValueError):
                continue
            width, height = _member_size(other)
            rects.append((origin[0], origin[1], width, height))
        return rects

    def _arm_release_snap(self, members: list) -> None:
        """Share one magnet across every node that settles on this frame.

        A multi-select drag moves the selection as one rigid body. Snapping
        each node to the others would pull that spacing closed.
        """
        self._release_snap = None
        self._snap_exclude = set()
        self._snap_skip_tags = set()
        settling: list[tuple[object, tuple[float, float]]] = []
        for member in members:
            read = self._read_member_display(member)
            if read is None:
                continue
            tag, display = read
            dragging = self._pointer_drag(tag, display, commit=False)
            expected = world_to_display(member.position, self.zoom, self.pan)
            moved = _display_drifted(display, expected)
            dragged = tag in self._dragged_nodes
            if dragging or moved or dragged:
                self._snap_skip_tags.add(tag)
                member_id = getattr(member, "member_id", None)
                if member_id is not None:
                    self._snap_exclude.add(str(member_id))
            if not dragging and (moved or dragged):
                settling.append((member, display))
        if len(settling) < 2:
            return
        rects: list[_SnapRect] = []
        for member, display in settling:
            world = display_to_world(display, self.zoom, self.pan)
            width, height = _member_size(member)
            rects.append((world[0], world[1], width, height))
        self._release_snap = magnet_delta(
            rects, self._peer_rects(None), node_snap_threshold(self.zoom)
        )

    def _snap_settled_world(self, member, world: list[float]) -> list[float]:
        release = self._release_snap
        if release is None:
            width, height = _member_size(member)
            release = magnet_delta(
                [(world[0], world[1], width, height)],
                self._peer_rects(member),
                node_snap_threshold(self.zoom),
            )
        dx, dy, snapped_x, snapped_y = release
        x = world[0] + dx
        y = world[1] + dy
        if not snapped_x:
            x = snap_to_unit(x, self.zoom)
        if not snapped_y:
            y = snap_to_unit(y, self.zoom)
        return [float(x), float(y)]

    def _sync_member_world_position(self, member: SamDeskMember) -> None:
        """Write a user drag back into world units.

        The raw pose is kept while the editor still has the pointer. When the
        drag settles, X and Y each magnetize to a nearby node. An axis with
        no magnet lands on the pixel grid, as an idle move always has.
        """
        read = self._read_member_display(member)
        if read is None:
            return
        tag, display = read
        expected = world_to_display(member.position, self.zoom, self.pan)
        moved = _display_drifted(display, expected)
        dragging = self._node_move_in_progress(tag, display)
        world = display_to_world(display, self.zoom, self.pan)
        if dragging:
            if moved:
                self._dragged_nodes.add(tag)
                member.position[0] = world[0]
                member.position[1] = world[1]
            return
        dragged = tag in self._dragged_nodes
        self._dragged_nodes.discard(tag)
        if not moved and not dragged:
            return
        snapped = self._snap_settled_world(member, world)
        changed = (
            abs(snapped[0] - float(member.position[0])) > 1e-6
            or abs(snapped[1] - float(member.position[1])) > 1e-6
        )
        member.position[0] = snapped[0]
        member.position[1] = snapped[1]
        parked = world_to_display(snapped, self.zoom, self.pan)
        if (
            changed
            or abs(parked[0] - display[0]) > 0.5
            or abs(parked[1] - display[1]) > 0.5
        ):
            self.apply_member_view(member)
            self.cables.apply_zoom_hooks(self.zoom)
        if changed and self.viewer is not None:
            # A settled drag is a design edit: ``place``.
            self.viewer.place(member)

    def _apply_zoom_to_member(self, member: SamDeskMember) -> None:
        apply_theme_zoom(self.zoom)
        self.apply_member_view(member)
        self.cables.apply_zoom_hooks(self.zoom)

    def tick(self, dt: float) -> None:
        """Advance cable animation and arrow-key panning by the frame time.

        A viewer first applies what its runner published since the last frame.
        """
        if self.viewer is not None:
            self.viewer.drain()
        self._pan_with_arrows(dt)
        self.cables.tick(dt)
        self._clamp_scroll()
        self._sync_height_pads()

    def _ensure_bottom_pad(self, member: SamDeskMember) -> str | None:
        """Append the canvas-owned spacer attribute. The node's own widgets stay put."""
        node = member.hosted_tag()
        if not dpg.does_item_exist(node):
            return None
        attr = f"{node}::bottom_pad"
        spacer = f"{node}::bottom_spacer"
        if dpg.does_item_exist(spacer):
            return spacer
        with dpg.node_attribute(
            parent=node, attribute_type=dpg.mvNode_Attr_Static, tag=attr
        ):
            dpg.add_spacer(tag=spacer, width=1, height=0)
        return spacer

    def _border_height(self, tag: str) -> int | None:
        """Laid-out border height. ``rect_size`` is that border, in screen pixels."""
        state = hit_test.item_state(tag)
        size = state.get("rect_size")
        if not size or len(size) < 2:
            return None
        height = float(size[1])
        if height <= 0.0:
            return None
        return int(round(height))

    def _spacer_height(self, tag: str) -> int:
        if not dpg.does_item_exist(tag):
            return 0
        try:
            return int(dpg.get_item_configuration(tag).get("height") or 0)
        except Exception:
            return 0

    def _sync_height_pads(self) -> None:
        """Pad every hosted node up to ``round(H1 · zoom)`` after it has laid out.

        Widget heights floor, so the natural border is never taller than the
        proportional one. The spacer is the difference. A zoom notch settles
        on the next frame: the rect Dear PyGui reports here is the previous
        render. Content that grows while zoom stays put (a well) updates
        ``H1`` by ``Δnatural / zoom`` so the pad does not swallow the growth.
        """
        live = set(self.model.members)
        for member_id in list(self._height_pads):
            if member_id not in live:
                self._height_pads.pop(member_id, None)
        for member in self.model.members.values():
            self._sync_height_pad(member)

    def _sync_height_pad(self, member: SamDeskMember) -> None:
        node = member.hosted_tag()
        if not dpg.does_item_exist(node):
            return
        spacer_tag = f"{node}::bottom_spacer"
        fresh = not dpg.does_item_exist(spacer_tag)
        if self._ensure_bottom_pad(member) is None:
            return
        if fresh:
            self._height_pads.pop(member.member_id, None)
        border = self._border_height(node)
        if border is None:
            return
        configured = self._spacer_height(spacer_tag)
        natural = border - configured
        if natural < 1:
            return
        zoom = float(self.zoom) if abs(float(self.zoom)) > 1e-9 else 1.0
        state = self._height_pads.setdefault(member.member_id, _HeightPad())
        if state.h1 is None:
            state.h1 = natural / zoom
            state.natural = natural
            state.zoom = zoom
            state.spacer = configured
            state.arm = False
            return
        zoom_changed = state.zoom is None or abs(float(state.zoom) - zoom) > 1e-6
        if zoom_changed:
            self._apply_height_spacer(spacer_tag, state, natural, zoom)
            state.natural = natural
            state.zoom = zoom
            state.arm = True
            return
        if state.arm:
            state.arm = False
            if state.natural is None or abs(natural - state.natural) > 0.5:
                self._apply_height_spacer(spacer_tag, state, natural, zoom)
                state.natural = natural
            return
        if state.natural is not None and abs(natural - state.natural) > 0.5:
            state.h1 += (natural - state.natural) / zoom
            state.natural = natural
            self._apply_height_spacer(spacer_tag, state, natural, zoom)

    def _apply_height_spacer(
        self, spacer_tag: str, state: _HeightPad, natural: int, zoom: float
    ) -> None:
        if state.h1 is None:
            return
        target = int(round(state.h1 * zoom))
        spacer = max(0, target - int(natural))
        if spacer == state.spacer and spacer == self._spacer_height(spacer_tag):
            state.spacer = spacer
            return
        if dpg.does_item_exist(spacer_tag):
            dpg.configure_item(spacer_tag, height=int(spacer))
        state.spacer = spacer

    def pan_by(self, dx: float, dy: float) -> None:
        """Shift the view in screen pixels. Positive moves the graph right and down.

        World positions stay put, so a saved graph does not keep the offset.
        """
        if dx == 0.0 and dy == 0.0:
            return
        self.pan[0] += float(dx)
        self.pan[1] += float(dy)
        for member in self.model.members.values():
            tag = member.hosted_tag()
            if not dpg.does_item_exist(tag):
                continue
            try:
                dpg.set_item_pos(
                    tag, world_to_display(member.position, self.zoom, self.pan)
                )
            except Exception:
                pass

    def _pan_with_arrows(self, dt: float) -> None:
        """Pan while an arrow is held. Right and down reveal that side of the graph."""
        if dt <= 0.0:
            return
        try:
            dragging = bool(dpg.is_mouse_button_down(dpg.mvMouseButton_Left))
        except Exception:
            dragging = False
        if dragging:
            return
        try:
            focused = dpg.get_focused_item()
        except Exception:
            focused = None
        if self._focus_wants_arrows(focused):
            return
        step = ARROW_PAN_PX_PER_SEC * float(dt)
        dx = 0.0
        dy = 0.0
        try:
            if dpg.is_key_down(dpg.mvKey_Left):
                dx += step
            if dpg.is_key_down(dpg.mvKey_Right):
                dx -= step
            if dpg.is_key_down(dpg.mvKey_Up):
                dy += step
            if dpg.is_key_down(dpg.mvKey_Down):
                dy -= step
        except Exception:
            return
        self.pan_by(dx, dy)

    def _focus_wants_arrows(self, focused) -> bool:
        if focused is None:
            return False
        try:
            kind = str(dpg.get_item_type(focused))
        except Exception:
            return False
        return any(token in kind for token in _ARROW_WIDGETS)

    def _clamp_scroll(self) -> None:
        if not dpg.does_item_exist(EDITOR_HOST_TAG):
            return
        try:
            if dpg.get_y_scroll(EDITOR_HOST_TAG) != 0:
                dpg.set_y_scroll(EDITOR_HOST_TAG, 0)
            if dpg.get_x_scroll(EDITOR_HOST_TAG) != 0:
                dpg.set_x_scroll(EDITOR_HOST_TAG, 0)
        except Exception:
            pass
