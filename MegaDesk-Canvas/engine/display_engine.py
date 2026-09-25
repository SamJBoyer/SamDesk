"""Display engine: MegaDesk FE nodes hosted in a Dear PyGui node_editor."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Callable, Iterable, Optional

import dearpygui.dearpygui as dpg

from megadesk_contracts import KIND_CLOUD, KIND_MACHINE, FeSpec
from megadesk_contracts.cables import bind_graph
from megadesk_contracts.chrome import MUTED

from engine.cables import CableGraph
from engine.display import editor_host_height
from engine.fonts import bind_font_tree, item_children, node_font_tag
from engine.graph_model import (
    GraphModel,
    available_graphs,
    read_graph_document,
    remember_last_graph,
)
from engine.icons import ICON_PX, get_icon_texture_for_path
from engine.megadesk_member import (
    NODE_EDITOR,
    MegaDeskMember,
    destroy_hosted_node,
    hosted_node_tag,
    member_id_from_hosted_tag,
)
from engine.megadesk_registry import (
    all_fe_specs,
    palette_key,
    parse_palette_key,
)
from engine.theme import apply_theme_zoom
from engine.zoom import (
    SCROLL_STEP,
    display_to_world,
    lock_scroll_offset,
    pan_after_zoom,
    scaled_span,
    screen_to_grid,
    scroll_after_wheel,
    snap_point_to_unit,
    wheel_steps,
    world_to_display,
    zoom_after_wheel,
)

log = logging.getLogger("megadesk.canvas")

GRAPH_WINDOW = "graph_window"
SIDEBAR_TAG = "catalog_sidebar"
CATALOG_BODY_TAG = "catalog_sidebar::body"
CATALOG_TOGGLE_TAG = "catalog_sidebar::toggle"
CANVAS_BODY_TAG = "canvas_body"
EDITOR_HOST_TAG = "graph_editor_host"
REF_NODE = "graph_ref_node"
PAYLOAD_TYPE = "MEGADESK_NODE"
SUPERVISOR_PANEL_TAG = "supervisor_panel_window"
SUPERVISOR_BODY_TAG = "supervisor_panel_window::body"
SUPERVISOR_TOGGLE_TAG = "supervisor_panel_window::toggle"
BOTTOM_BAR_TAG = "bottom_bar"
GRAPH_SELECT_TAG = "graph_bar::select"
# Dear ImGui's small combo popup shows at most four rows. The list is an ImGui
# popup, so its height is CalcMaxPopupHeightFromItemCount on the global theme:
# font_body 16, ItemSpacing.y 5, WindowPadding.y 8.
_GRAPH_SELECT_ROWS = 4
_GRAPH_SELECT_FONT = 16.0
_GRAPH_SELECT_SPACING = 5.0
_GRAPH_SELECT_PAD = 8.0

CATALOG_WIDTH = 196
SUPERVISOR_WIDTH = 300
CATALOG_TOGGLE_LABEL = "catalog"
SUPERVISOR_TOGGLE_LABEL = "supervisor"
PANE_HEADER_HEIGHT = 22
COLLAPSED_PANEL_WIDTH = 108
_WINDOW_PAD = 24
_PANE_GAP = 8
MINIMAP_LOCATION = dpg.mvNodeMiniMap_Location_BottomRight


class DisplayEngine:
    def __init__(self, model: GraphModel) -> None:
        self.model = model
        # Set by the graph bar so it can re-read the model after a load / save.
        self.on_graph_changed: Optional[Callable[[], None]] = None
        self.graph_bar = None
        self.catalog_expanded = True
        self.supervisor_expanded = True
        self.supervisor_enabled = False
        self.on_member_selected: Optional[Callable[[str, tuple[str, ...]], None]] = None
        self._selected_member_id: Optional[str] = None
        self.minimap = True
        self.fill_display = False
        self.display_size: Optional[tuple[int, int]] = None
        self._display_check_at = 0.0
        self.zoom = 1.0
        self.pan = [0.0, 0.0]
        self._pointer: Optional[list[float]] = None
        self.cables = CableGraph()
        self._last_tick = time.perf_counter()
        # Last editor-grid pose per hosted node, used to detect an in-progress drag.
        self._last_node_display: dict[str, tuple[float, float]] = {}
        # Child windows whose mouse-wheel scroll this engine owns (10px steps).
        self._discrete_scroll_tags: set = set()

    def on_pointer_move(self, sender, app_data, user_data=None) -> None:
        """Cache viewport pointer so wheel zoom can follow the live cursor."""
        try:
            mouse = dpg.get_mouse_pos(local=False)
            if mouse is not None and len(mouse) >= 2:
                self._pointer = [float(mouse[0]), float(mouse[1])]
                return
        except Exception:
            pass
        if app_data is None:
            return
        try:
            self._pointer = [float(app_data[0]), float(app_data[1])]
        except (TypeError, ValueError, IndexError):
            pass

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

    def _editor_grid_sample(self) -> Optional[tuple[list[float], list[float]]]:
        """A live screen↔grid pair. Hidden REF_NODE rects are not usable."""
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
        return self._grid_sample(REF_NODE)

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
        if not dpg.does_item_exist(NODE_EDITOR):
            return
        try:
            selected_links = list(dpg.get_selected_links(NODE_EDITOR) or [])
        except Exception:
            selected_links = []
        for item in selected_links:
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
            if member_id:
                to_delete.append(member_id)

        for member_id in to_delete:
            node_tag = hosted_node_tag(member_id)
            self.cables.forget_node(node_tag)
            self._store_connections()
            self.model.delete_node(member_id)
            destroy_hosted_node(node_tag)

        try:
            dpg.clear_selected_nodes(NODE_EDITOR)
        except Exception:
            pass

    def on_key_press(self, sender, app_data, user_data=None) -> None:
        if app_data != dpg.mvKey_Delete:
            return
        # Don't delete nodes while typing in an input.
        try:
            focused = dpg.get_focused_item()
        except Exception:
            focused = None
        if focused is not None:
            try:
                itype = str(dpg.get_item_type(focused))
                if "InputText" in itype or "InputInt" in itype or "InputFloat" in itype:
                    return
            except Exception:
                pass
        self.delete_selected()

    # --- Catalog drop ---

    def on_graph_drop(self, sender, app_data, user_data=None) -> None:
        key = app_data
        megadesk_name = parse_palette_key(str(key)) if key else None
        if megadesk_name is None:
            return
        display = self.editor_drop_pos()
        world = snap_point_to_unit(
            display_to_world(display, self.zoom, self.pan), self.zoom
        )
        member = self.model.add_megadesk_node(
            megadesk_name, position=(float(world[0]), float(world[1]))
        )
        self._maybe_launch_backend(member)
        member.open_on_graph(parent=NODE_EDITOR)
        # The node theme is created at 1×. Scale it before the board measures,
        # or a drop while zoomed lays out against full-size item gaps.
        apply_theme_zoom(self.zoom)
        self.apply_member_view(member)
        self.cables.apply_zoom_hooks(self.zoom)
        self._notify_graph_changed()

    def _backend_endpoints_for(self, members: Iterable[MegaDeskMember]) -> set[str]:
        """FeSpec.backends listed on graph members (not chrome like VoiceDeck)."""
        endpoints: set[str] = set()
        for member in members:
            spec = member.spec
            if spec is None:
                continue
            endpoints.update(str(ep) for ep in (spec.backends or ()) if ep)
        return endpoints

    def _kill_running_backends(self, endpoints: set[str]) -> set[str]:
        """Queue KILLREQUEST for running BEs whose endpoint is in ``endpoints``.

        Fire-and-forget: the old process may still appear in ``list_running``
        when the new graph launches. Returns the endpoints we asked to kill so
        the caller can force-relaunch those only. Redis / Supervisor down is
        logged and ignored — graph load must not fail the UI.
        """
        if not endpoints:
            return set()
        killed: set[str] = set()
        try:
            from megadesk_contracts import SupervisorClient

            client = SupervisorClient()
            if not client.redis_ok():
                log.warning(
                    "Skip BE kill on graph switch: Redis not reachable at %s",
                    client.redis_url,
                )
                return set()
            if not client.backend_ok():
                log.warning(
                    "Skip BE kill on graph switch: Supervisor BE not alive"
                )
                return set()
            for entry in client.list_running():
                endpoint = (entry.get("node_endpoint") or "").strip()
                unique_id = (entry.get("unique_id") or "").strip()
                if not endpoint or endpoint not in endpoints or not unique_id:
                    continue
                entry_id = client.kill_node(endpoint, unique_id)
                killed.add(endpoint)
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
        member: Optional[MegaDeskMember],
        *,
        force_relaunch: frozenset[str] | set[str] | None = None,
        launched: set[str] | None = None,
    ) -> None:
        """XADD LAUNCHREQUEST for each BE the hosted FeSpec lists.

        The spec is the member's own — built around its graph parameters — so
        ``backend_parameters`` is whatever subset that node wants its BE to
        start with. ``MEMBER_ID`` is always the graph member id so a WORK
        sink BE can subscribe to ``WORK:<member_id>``.

        Endpoints in ``force_relaunch`` are launched even if ``list_running``
        still shows them (async kill after a graph switch). Catalog drop leaves
        ``force_relaunch`` empty so an already-alive BE is not duplicated.
        """
        if member is None:
            return
        spec = member.spec
        endpoints = tuple(spec.backends) if spec is not None else ()
        if not endpoints:
            return
        node_name = spec.name
        parameters = dict(spec.backend_parameters or {})
        parameters["MEMBER_ID"] = member.member_id
        force = frozenset(force_relaunch or ())
        launched_now = launched if launched is not None else set()
        try:
            from megadesk_contracts import SupervisorClient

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
                    "Skip BE launch for %s: Supervisor BE not alive "
                    "(canvas should start it on launch; use Supervisor panel Start BE)",
                    node_name,
                )
                return
            already = {
                (e.get("node_endpoint") or "")
                for e in client.list_running()
            }
            for endpoint in endpoints:
                if endpoint in launched_now:
                    log.info(
                        "BE %s already requested this pass; skip LAUNCHREQUEST",
                        endpoint,
                    )
                    continue
                if endpoint in already and endpoint not in force:
                    log.info("BE %s already alive; skip LAUNCHREQUEST", endpoint)
                    continue
                entry_id = client.launch_node(endpoint, parameters=parameters)
                launched_now.add(endpoint)
                log.info("LAUNCHREQUEST %s -> %s", endpoint, entry_id)
        except Exception:
            log.exception("BE launch failed for MegaDesk node %s", node_name)

    # --- MegaDesk node hosting ---

    def host_member(self, member: MegaDeskMember) -> None:
        member.open_on_graph(parent=NODE_EDITOR)
        self.apply_member_view(member)

    def host_all_members(
        self, *, force_relaunch: frozenset[str] | set[str] | None = None
    ) -> None:
        """Host each of the graph's FEs and start the BEs their FeSpecs list."""
        force = frozenset(force_relaunch or ())
        launched: set[str] = set()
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

    def sync_members(self) -> None:
        """Sync node positions into the model; process close-button deletes."""
        pending_delete: list[str] = []
        for member in list(self.model.members.values()):
            if member.consume_pending_delete():
                pending_delete.append(member.member_id)
                continue
            if member.is_hosted():
                self._sync_member_world_position(member)
            elif dpg.does_item_exist(member.hosted_tag()):
                # Stale binding — re-attach or destroy.
                member._node_tag = member.hosted_tag()
                self._sync_member_world_position(member)

        for member_id in pending_delete:
            if member_id == self._selected_member_id:
                self._selected_member_id = None
            node_tag = hosted_node_tag(member_id)
            self._last_node_display.pop(str(node_tag), None)
            self.cables.forget_node(node_tag)
            self._store_connections()
            self.model.delete_node(member_id)
            destroy_hosted_node(node_tag)
        if pending_delete:
            self._notify_graph_changed()
        self._sync_canvas_selection()
        self.tick()
        self.follow_display()

    # --- graph file operations (driven by the graph bar) ---

    def _notify_graph_changed(self) -> None:
        if self.on_graph_changed is None:
            return
        try:
            self.on_graph_changed()
        except Exception:
            log.exception("Graph bar refresh failed")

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
        """Open another graph: validate, swap the board, relaunch its BEs.

        ``GraphError`` propagates so the bar can show why a file was refused;
        the open graph is still intact when it does.

        Order matters: while old pins still exist, delete live cable widgets and
        their themes; kill outgoing member backends; then tear down frontends,
        seat the new graph, and LAUNCHREQUEST even if a just-killed endpoint is
        still listed in ``list_running``.
        """
        candidate = Path(path)
        # Validate before tearing cables or the board so refusal leaves both intact.
        read_graph_document(candidate)

        outgoing = self._backend_endpoints_for(self.model.members.values())
        self.cables.reset()
        force_relaunch = self._kill_running_backends(outgoing)
        self.model.load_from(candidate)
        remember_last_graph(self.model.path)
        self.host_all_members(force_relaunch=force_relaunch)
        self._notify_graph_changed()

    def save_graph(self) -> None:
        self.sync_members()
        self._store_connections()
        self.model.save()
        self._notify_graph_changed()

    def save_graph_as(self, path: Path) -> None:
        self.sync_members()
        self._store_connections()
        self.model.save_as(path)
        remember_last_graph(self.model.path)
        self._notify_graph_changed()

    def delete_graph(self) -> None:
        """Delete the open graph's file, then fall back to another one.

        With nothing left to fall back to the board is cleared, and the model
        keeps pointing at the deleted path so a later Save recreates it.
        """
        self.model.delete_file()
        remaining = [p for p in available_graphs() if p != self.model.path]
        if remaining:
            self.load_graph(remaining[0])
            return
        outgoing = self._backend_endpoints_for(self.model.members.values())
        self.cables.reset()
        self._kill_running_backends(outgoing)
        self.model.close_all()
        self._notify_graph_changed()

    def capture_parameters(self) -> dict[str, dict[str, str]]:
        """Push live sub-GUI values and cables into the graph, and save it."""
        captured = self.model.capture_parameters()
        self._store_connections()
        self.model.save()
        self._notify_graph_changed()
        return captured

    def _store_connections(self) -> None:
        """Copy live cables into the graph document (disk write is the caller's)."""
        self.model.connections = self.cables.export_connections()

    def _sync_canvas_selection(self) -> None:
        """When the operator selects a hosted node, show that node's Supervisor log."""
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
        if member_id is None or self.on_member_selected is None:
            return
        member = self.model.members[member_id]
        backends = tuple(member.spec.backends or ())
        self.on_member_selected(member.name, backends)

    def _member_id_from_selection(self, raw) -> Optional[str]:
        """Map a node-editor selection to a hosted member.

        ``get_selected_nodes`` returns the numeric item id. Hosted nodes are
        addressed by their ``megadesk::`` alias, so the id has to be resolved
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
        """Show logs for a canvas member (same path as a node_editor selection)."""
        if member_id not in self.model.members:
            return
        self._selected_member_id = member_id
        if self.on_member_selected is None:
            return
        member = self.model.members[member_id]
        self.on_member_selected(member.name, tuple(member.spec.backends or ()))

    # --- Catalog / Supervisor chrome ---

    def toggle_catalog(self) -> None:
        self.catalog_expanded = not self.catalog_expanded
        self.relayout_chrome()

    def toggle_supervisor(self) -> None:
        if not self.supervisor_enabled:
            return
        self.supervisor_expanded = not self.supervisor_expanded
        self.relayout_chrome()

    def toggle_minimap(self) -> None:
        self.minimap = not self.minimap
        if dpg.does_item_exist(NODE_EDITOR):
            dpg.configure_item(NODE_EDITOR, minimap=self.minimap)

    def _configure_pane_toggle(self, tag: str, *, expanded: bool, label: str) -> None:
        if not dpg.does_item_exist(tag):
            return
        dpg.configure_item(
            tag,
            label=label,
            show=True,
            width=-1,
            height=-1 if not expanded else PANE_HEADER_HEIGHT,
        )

    def relayout_chrome(self) -> None:
        """Size Catalog, editor, and Supervisor as one chrome row."""
        vp_w = dpg.get_viewport_client_width() or 1280
        vp_h = dpg.get_viewport_client_height() or 800
        if dpg.does_item_exist(GRAPH_WINDOW):
            dpg.set_item_width(GRAPH_WINDOW, vp_w)
            dpg.set_item_height(GRAPH_WINDOW, vp_h)

        cat_w = CATALOG_WIDTH if self.catalog_expanded else COLLAPSED_PANEL_WIDTH
        sup_w = 0
        if self.supervisor_enabled and dpg.does_item_exist(SUPERVISOR_PANEL_TAG):
            sup_w = (
                SUPERVISOR_WIDTH if self.supervisor_expanded else COLLAPSED_PANEL_WIDTH
            )
        gaps = _PANE_GAP + (_PANE_GAP if sup_w else 0)
        editor_w = max(160, int(vp_w) - cat_w - sup_w - _WINDOW_PAD - gaps)
        body_h = editor_host_height(vp_h)

        if dpg.does_item_exist(SIDEBAR_TAG):
            dpg.configure_item(SIDEBAR_TAG, width=cat_w, height=body_h, show=True)
        if dpg.does_item_exist(CATALOG_BODY_TAG):
            dpg.configure_item(CATALOG_BODY_TAG, show=self.catalog_expanded)
        self._configure_pane_toggle(
            CATALOG_TOGGLE_TAG,
            expanded=self.catalog_expanded,
            label=CATALOG_TOGGLE_LABEL,
        )
        if dpg.does_item_exist(EDITOR_HOST_TAG):
            dpg.configure_item(EDITOR_HOST_TAG, width=editor_w, height=body_h)
        if dpg.does_item_exist(SUPERVISOR_PANEL_TAG):
            dpg.configure_item(
                SUPERVISOR_PANEL_TAG,
                width=sup_w,
                height=body_h,
                show=True,
            )
        if dpg.does_item_exist(SUPERVISOR_BODY_TAG):
            dpg.configure_item(SUPERVISOR_BODY_TAG, show=self.supervisor_expanded)
        self._configure_pane_toggle(
            SUPERVISOR_TOGGLE_TAG,
            expanded=self.supervisor_expanded,
            label=SUPERVISOR_TOGGLE_LABEL,
        )

    # --- Catalog sidebar ---

    def build_sidebar(self, parent: Optional[str] = None) -> None:
        if parent is None:
            parent = (
                CATALOG_BODY_TAG
                if dpg.does_item_exist(CATALOG_BODY_TAG)
                else SIDEBAR_TAG
            )
        if not dpg.does_item_exist(parent):
            return

        dpg.delete_item(parent, children_only=True)

        cols = 3
        cell_w = ICON_PX + 16

        with dpg.child_window(
            parent=parent,
            width=-1,
            height=-1,
            border=False,
            autosize_x=False,
            autosize_y=False,
        ):
            specs = list(all_fe_specs())
            machine = [spec for spec in specs if spec.kind != KIND_CLOUD]
            cloud = [spec for spec in specs if spec.kind == KIND_CLOUD]
            self._add_palette_kind(KIND_MACHINE, machine, cols=cols, cell_w=cell_w)
            if cloud:
                self._add_palette_kind(KIND_CLOUD, cloud, cols=cols, cell_w=cell_w)

    def _add_palette_kind(
        self,
        kind: str,
        specs: list[FeSpec],
        *,
        cols: int,
        cell_w: int,
    ) -> None:
        dpg.add_text(kind, color=MUTED)
        if not specs:
            dpg.add_spacer(height=4)
            return
        entries = [
            (
                palette_key(spec.name),
                spec.name,
                spec.description or "",
                spec.icon,
            )
            for spec in specs
        ]
        for i in range(0, len(entries), cols):
            with dpg.group(horizontal=True):
                for key, label, description, icon_path in entries[i : i + cols]:
                    tex = get_icon_texture_for_path(icon_path, tag_suffix=key, name=label)
                    with dpg.group():
                        btn = dpg.add_image_button(
                            tex,
                            width=ICON_PX,
                            height=ICON_PX,
                        )
                        with dpg.drag_payload(
                            parent=btn,
                            drag_data=key,
                            payload_type=PAYLOAD_TYPE,
                        ):
                            dpg.add_text(label)
                        with dpg.tooltip(btn):
                            dpg.add_text(label)
                            if description:
                                dpg.add_text(
                                    description,
                                    wrap=220,
                                    color=MUTED,
                                )
            dpg.add_spacer(height=6)

    def follow_display(self) -> None:
        """When filling Xvfb, follow RandR (Selkies resize)."""
        if not self.fill_display:
            return
        import time

        from engine import display

        now = time.perf_counter()
        if now - self._display_check_at < 0.5:
            return
        self._display_check_at = now
        size = display.read_display_size()
        if not size or size == self.display_size:
            return
        self.display_size = size
        dpg.set_viewport_width(size[0])
        dpg.set_viewport_height(size[1])
        dpg.set_viewport_pos([0, 0])
        self.relayout_chrome()

    def on_viewport_resize(self) -> None:
        self.relayout_chrome()

    # --- cables / zoom ---

    def bind(self) -> None:
        bind_graph(self.cables)
        self.cables.ensure_themes()

    def shutdown_bus(self) -> None:
        bind_graph(None)
        self.cables.reset()

    def note(self, text: str) -> None:
        self.cables.last_note = text
        bar = self.graph_bar
        if bar is not None:
            bar.note(text)

    def on_link(self, sender, app_data, user_data=None) -> None:
        note = self.cables.on_link(sender, app_data)
        self._store_connections()
        if note:
            self.note(note)

    def on_delink(self, sender, app_data, user_data=None) -> None:
        note = self.cables.on_delink(sender, app_data)
        self._store_connections()
        self.note(note)

    def clear_cables(self) -> None:
        self.note(self.cables.clear_links())
        self._store_connections()

    def rewire_demo(self) -> None:
        self.note(self.cables.rewire_demo(self.model.members))
        self._store_connections()

    def on_wheel(self, sender, app_data, user_data=None) -> None:
        try:
            if self._canvas_hovered():
                self.zoom_by(float(app_data or 0))
            self._scroll_at_pointer(float(app_data or 0))
            self._clamp_scroll()
        except Exception:
            log.exception("zoom failed")
            self.note("error — zoom failed  (see logs)")

    def _item_state(self, tag) -> dict:
        if not dpg.does_item_exist(tag):
            return {}
        try:
            return dpg.get_item_state(tag) or {}
        except Exception:
            return {}

    def _is_hovered(self, tag) -> bool:
        return bool(self._item_state(tag).get("hovered"))

    def _screen_rect(self, state: dict):
        """Viewport rect from item state, or None when it is not laid out.

        Nodes publish ``rect_min`` / ``rect_max``. Child windows (the side
        panes) publish ``pos`` + ``rect_size`` instead. A zero rect, which the
        node editor reports, is ignored so ``pos`` cannot be read as screen
        space — for a node that field is the editor grid.
        """
        rect_min = state.get("rect_min")
        rect_max = state.get("rect_max")
        if rect_min is not None or rect_max is not None:
            if (
                not rect_min
                or not rect_max
                or len(rect_min) < 2
                or len(rect_max) < 2
            ):
                return None
            left, top = float(rect_min[0]), float(rect_min[1])
            right, bottom = float(rect_max[0]), float(rect_max[1])
            if right <= left or bottom <= top:
                return None
            return left, top, right, bottom
        pos = state.get("pos")
        size = state.get("rect_size")
        if not pos or not size or len(pos) < 2 or len(size) < 2:
            return None
        left, top = float(pos[0]), float(pos[1])
        right = left + float(size[0])
        bottom = top + float(size[1])
        if right <= left or bottom <= top:
            return None
        return left, top, right, bottom

    def _pointer_inside(self, tag) -> bool:
        """True when the cursor sits inside ``tag``'s laid-out screen rect."""
        if not tag or not dpg.does_item_exist(tag):
            return False
        try:
            if not dpg.is_item_shown(tag):
                return False
        except Exception:
            pass
        rect = self._screen_rect(self._item_state(tag))
        if rect is None:
            return False
        left, top, right, bottom = rect
        x, y = self._viewport_pointer()
        return left <= x <= right and top <= y <= bottom

    def _subtree_hovered(self, tag, seen: Optional[set] = None) -> bool:
        """True when ``tag`` or any descendant is the hovered widget."""
        if not tag:
            return False
        seen = seen if seen is not None else set()
        key = str(tag)
        if key in seen:
            return False
        seen.add(key)
        if self._is_hovered(tag):
            return True
        for child in item_children(tag):
            if self._subtree_hovered(child, seen):
                return True
        return False

    def _graph_select_popup_rect(self):
        """Viewport rect of the open graph dropdown, or None when it is closed.

        Dear PyGui draws the combo list as an ImGui popup, not as a child of
        ``graph_bar``. While that popup is open the combo's rect collapses to
        a zero-height line along the button's bottom edge; the list hangs
        below it, over the canvas.
        """
        if not dpg.does_item_exist(GRAPH_SELECT_TAG):
            return None
        state = self._item_state(GRAPH_SELECT_TAG)
        rect_min = state.get("rect_min")
        rect_max = state.get("rect_max")
        if (
            not rect_min
            or not rect_max
            or len(rect_min) < 2
            or len(rect_max) < 2
        ):
            return None
        left, top = float(rect_min[0]), float(rect_min[1])
        right, bottom = float(rect_max[0]), float(rect_max[1])
        if right <= left or bottom - top > 0.5:
            return None
        rows = self._graph_select_rows()
        if rows <= 0:
            return None
        height = (
            (_GRAPH_SELECT_FONT + _GRAPH_SELECT_SPACING) * rows
            - _GRAPH_SELECT_SPACING
            + _GRAPH_SELECT_PAD * 2
        )
        return left, top, right, top + height

    def _graph_select_rows(self) -> int:
        """Visible rows in the open graph list, capped at ImGui's small height."""
        try:
            cfg = dpg.get_item_configuration(GRAPH_SELECT_TAG) or {}
        except Exception:
            return _GRAPH_SELECT_ROWS
        items = cfg.get("items")
        if not isinstance(items, (list, tuple)):
            return _GRAPH_SELECT_ROWS
        return max(0, min(len(items), _GRAPH_SELECT_ROWS))

    def _canvas_hovered(self) -> bool:
        """Wheel zoom only while the cursor is on empty canvas.

        Hover lands on the inner log or list, not on the pane or node that
        owns it, so a wheel notch there used to zoom the whole graph. Those
        surfaces keep the wheel and scroll themselves. The graph dropdown is
        the same kind of surface, even though it is not parented under the bar.
        """
        for tag in (SIDEBAR_TAG, SUPERVISOR_PANEL_TAG, "graph_bar", BOTTOM_BAR_TAG):
            if self._pointer_inside(tag) or self._subtree_hovered(tag):
                return False
        popup = self._graph_select_popup_rect()
        if popup is not None:
            left, top, right, bottom = popup
            x, y = self._viewport_pointer()
            if left <= x <= right and top <= y <= bottom:
                return False
        for member in self.model.members.values():
            tag = member.hosted_tag()
            if self._pointer_inside(tag) or self._subtree_hovered(tag):
                return False
        for tag in (NODE_EDITOR, EDITOR_HOST_TAG):
            if self._pointer_inside(tag) or self._is_hovered(tag):
                return True
        return False

    def zoom_by(self, wheel_delta: float, origin=None) -> None:
        old = self.zoom
        new = zoom_after_wheel(old, wheel_delta)
        if abs(new - old) < 1e-6:
            return
        if origin is None:
            origin = self.editor_drop_pos()
        self.pan = pan_after_zoom(self.pan, old, new, origin)
        self.zoom = new
        self.cables.zoom = new
        apply_theme_zoom(new)
        for member in self.model.members.values():
            self.apply_member_view(member)
        self.cables.apply_zoom_hooks(new)
        self.note(f"zoom {new:.0%}")

    def apply_member_view(self, member: MegaDeskMember) -> None:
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

    def _scale_member_content(self, member: MegaDeskMember) -> None:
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
        display_xy = (float(display[0]), float(display[1]))
        key = str(tag)
        prev = self._last_node_display.get(key)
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

    def _sync_member_world_position(self, member: MegaDeskMember) -> None:
        """Write a user drag back into world units; snap once the node is idle."""
        tag = member._node_tag or member.hosted_tag()
        if not dpg.does_item_exist(tag):
            return
        try:
            display = dpg.get_item_pos(tag)
        except Exception:
            return
        if display is None or len(display) < 2:
            return
        expected = world_to_display(member.position, self.zoom, self.pan)
        moved = (
            abs(float(display[0]) - expected[0]) > 0.5
            or abs(float(display[1]) - expected[1]) > 0.5
        )
        dragging = self._node_move_in_progress(tag, display)
        if moved:
            world = display_to_world(display, self.zoom, self.pan)
            if not dragging:
                world = snap_point_to_unit(world, self.zoom)
            member.position[0] = world[0]
            member.position[1] = world[1]
        if moved and not dragging:
            self.apply_member_view(member)
            self.cables.apply_zoom_hooks(self.zoom)

    def _apply_zoom_to_member(self, member: MegaDeskMember) -> None:
        apply_theme_zoom(self.zoom)
        self.apply_member_view(member)
        self.cables.apply_zoom_hooks(self.zoom)

    def tick(self) -> None:
        now = time.perf_counter()
        dt = min(now - self._last_tick, 0.05)
        self._last_tick = now
        self.cables.tick(dt)
        self._clamp_scroll()
        self._lock_scroll_positions()

    def _clamp_scroll(self) -> None:
        for tag in (GRAPH_WINDOW, EDITOR_HOST_TAG):
            if not dpg.does_item_exist(tag):
                continue
            try:
                if dpg.get_y_scroll(tag) != 0:
                    dpg.set_y_scroll(tag, 0)
                if dpg.get_x_scroll(tag) != 0:
                    dpg.set_x_scroll(tag, 0)
            except Exception:
                pass

    def _child_ids(self, tag) -> list:
        try:
            children = dpg.get_item_children(tag)
        except Exception:
            return []
        if not children:
            return []
        if isinstance(children, dict):
            kids = []
            for slot_kids in children.values():
                if slot_kids:
                    kids.extend(slot_kids)
            return kids
        return list(children)

    def _is_scroll_window(self, tag) -> bool:
        try:
            itype = str(dpg.get_item_type(tag) or "")
        except Exception:
            return False
        return "Window" in itype

    def _scroll_limits(self, tag) -> tuple[float, float]:
        try:
            return float(dpg.get_y_scroll_max(tag) or 0), float(dpg.get_x_scroll_max(tag) or 0)
        except Exception:
            return 0.0, 0.0

    def _remember_tag(self, tag):
        """Alias when the item has one. Digit strings are not Dear PyGui ids."""
        if isinstance(tag, str):
            return tag
        try:
            alias = dpg.get_item_alias(tag)
        except Exception:
            alias = None
        if alias:
            return str(alias)
        return tag

    def _claim_scroll_window(self, tag) -> bool:
        """Take over mouse-wheel scrolling so ImGui's font-sized step cannot apply."""
        key = self._remember_tag(tag)
        if key in self._discrete_scroll_tags:
            return True
        try:
            cfg = dpg.get_item_configuration(tag) or {}
        except Exception:
            cfg = {}
        if cfg.get("no_scroll_with_mouse"):
            return False
        self._discrete_scroll_tags.add(key)
        try:
            dpg.configure_item(tag, no_scroll_with_mouse=True)
        except Exception:
            pass
        return True

    def _read_scroll(self, tag, axis: str) -> float:
        getter = dpg.get_y_scroll if axis == "y" else dpg.get_x_scroll
        try:
            return float(getter(tag) or 0)
        except Exception:
            return 0.0

    def _write_scroll(self, tag, axis: str, value: float) -> None:
        setter = dpg.set_y_scroll if axis == "y" else dpg.set_x_scroll
        kwargs = {}
        flag = getattr(dpg, "mvSetScrollFlags_Both", None)
        if flag is not None:
            kwargs["when"] = flag
        try:
            setter(tag, float(value), **kwargs)
        except TypeError:
            try:
                setter(tag, float(value))
            except Exception:
                pass
        except Exception:
            pass

    def _wheel_axis(self, y_max: float, x_max: float) -> str | None:
        horizontal = False
        for name in ("mvKey_Shift", "mvKey_ModShift"):
            code = getattr(dpg, name, None)
            if code is None:
                continue
            try:
                horizontal = bool(dpg.is_key_down(code))
            except Exception:
                horizontal = False
            if horizontal:
                break
        if horizontal and x_max > 0:
            return "x"
        if y_max > 0:
            return "y"
        if x_max > 0:
            return "x"
        return None

    def _snap_window_scroll(self, tag, y_max: float, x_max: float) -> None:
        for axis, limit in (("y", y_max), ("x", x_max)):
            if limit <= 0:
                continue
            current = self._read_scroll(tag, axis)
            locked = lock_scroll_offset(current, SCROLL_STEP, limit)
            if abs(locked - current) >= 0.5:
                self._write_scroll(tag, axis, locked)

    def _lock_scroll_positions(self) -> None:
        """Keep resting scroll positions on the 10px grid."""
        try:
            dragging = bool(dpg.is_mouse_button_down(dpg.mvMouseButton_Left))
        except Exception:
            dragging = False
        seen: set = set()

        def walk(tag) -> None:
            key = self._remember_tag(tag)
            if key in seen or not dpg.does_item_exist(tag):
                return
            seen.add(key)
            for child in self._child_ids(tag):
                walk(child)
            if key in (GRAPH_WINDOW, EDITOR_HOST_TAG) or not self._is_scroll_window(tag):
                return
            y_max, x_max = self._scroll_limits(tag)
            if y_max <= 0 and x_max <= 0:
                return
            if not self._claim_scroll_window(tag):
                return
            if not dragging:
                self._snap_window_scroll(tag, y_max, x_max)

        if dpg.does_item_exist(GRAPH_WINDOW):
            walk(GRAPH_WINDOW)
        self._discrete_scroll_tags = {
            tag for tag in self._discrete_scroll_tags if dpg.does_item_exist(tag)
        }

    def _scroll_at_pointer(self, wheel_delta: float) -> None:
        """Move the scrollable window under the pointer by exactly 10px per notch."""
        if wheel_steps(wheel_delta) == 0.0:
            return
        best: tuple[int, object, str, float] | None = None
        seen: set = set()

        def walk(tag, depth: int) -> bool:
            nonlocal best
            key = self._remember_tag(tag)
            if key in seen or not dpg.does_item_exist(tag):
                return False
            seen.add(key)
            hit = self._is_hovered(tag)
            for child in self._child_ids(tag):
                if walk(child, depth + 1):
                    hit = True
            if (
                hit
                and key not in (GRAPH_WINDOW, EDITOR_HOST_TAG)
                and self._is_scroll_window(tag)
            ):
                y_max, x_max = self._scroll_limits(tag)
                axis = self._wheel_axis(y_max, x_max)
                if axis is not None and self._claim_scroll_window(tag):
                    limit = y_max if axis == "y" else x_max
                    if best is None or depth >= best[0]:
                        best = (depth, tag, axis, limit)
            return hit

        if dpg.does_item_exist(GRAPH_WINDOW):
            walk(GRAPH_WINDOW, 0)
        if best is None:
            return
        _depth, tag, axis, limit = best
        current = self._read_scroll(tag, axis)
        updated = scroll_after_wheel(current, wheel_delta, SCROLL_STEP, limit)
        if abs(updated - current) >= 0.5:
            self._write_scroll(tag, axis, updated)
