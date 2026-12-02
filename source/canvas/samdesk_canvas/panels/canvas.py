"""Center panel: the node_editor board that hosts SamDesk FE nodes.

The board itself is :class:`DisplayEngine` (``self.board``); this panel wires it
into the engine's frame, input, and menus. Since #504 the board views the
selected graph's runner (``board.viewer``); ``CANVAS:VIEW`` (the graphs tab's
**view**) switches which runner it views and sends nothing.
"""

from __future__ import annotations

import logging
from pathlib import Path

import dearpygui.dearpygui as dpg
from samdesk_contracts.pubsub import CANVAS_VIEW, STATUS, TONE_OK, TONE_WARN, Fields
from samdesk_ui.panel import CENTER, Panel, Pointer

from samdesk_canvas.board.display_engine import (
    EDITOR_HOST_TAG,
    MINIMAP_LOCATION,
    NODE_EDITOR,
    PAYLOAD_TYPE,
    REF_NODE,
    DisplayEngine,
)
from samdesk_canvas.board.graph_model import GraphError, GraphModel, graph_path_for_name
from samdesk_canvas.board.theme import reset_node_themes

log = logging.getLogger("samdesk.canvas")

GRAPH_MENU = "Graph"
VIEW_MENU = "View"


class CanvasPanel(Panel):
    panel_id = "canvas"
    slot = CENTER
    tag = EDITOR_HOST_TAG

    def __init__(
        self, model: GraphModel, *, save_on_shutdown: bool = False, local_logic: bool = False
    ) -> None:
        """``save_on_shutdown`` saves the viewed graph when the engine stops (a
        ``save`` design command to its runner). The operator app sets it;
        harnesses leave it off. ``local_logic`` is the legacy board that hosts
        node logic itself (test harness only, until wave 5).
        """
        super().__init__()
        self.board = DisplayEngine(model, local_logic=local_logic)
        self.save_on_shutdown = save_on_shutdown
        # Set once every member is hosted and the cables are seated. A boot
        # that fails earlier shuts down with this False: saving then would
        # write the live (still empty) cable set over the file's cables.
        self._board_ready = False

    def build_menus(self) -> None:
        graph = self.host.menu(GRAPH_MENU)
        if dpg.get_item_children(graph, slot=1):
            dpg.add_separator(parent=graph)
        dpg.add_menu_item(
            label="Clear cables", parent=graph, callback=self.board.clear_cables
        )
        dpg.add_menu_item(
            label="Minimap",
            parent=self.host.menu(VIEW_MENU),
            callback=self.board.toggle_minimap,
        )

    def build(self, parent: str) -> None:
        board = self.board
        with dpg.theme() as ref_theme:
            with dpg.theme_component(dpg.mvNode):
                dpg.add_theme_style(
                    dpg.mvNodeStyleVar_NodePadding, 0, 0, category=dpg.mvThemeCat_Nodes
                )
                dpg.add_theme_style(
                    dpg.mvNodeStyleVar_NodeBorderThickness,
                    0,
                    category=dpg.mvThemeCat_Nodes,
                )
                for color in (
                    dpg.mvNodeCol_NodeBackground,
                    dpg.mvNodeCol_NodeBackgroundHovered,
                    dpg.mvNodeCol_NodeBackgroundSelected,
                    dpg.mvNodeCol_TitleBar,
                    dpg.mvNodeCol_TitleBarHovered,
                    dpg.mvNodeCol_TitleBarSelected,
                    dpg.mvNodeCol_NodeOutline,
                ):
                    dpg.add_theme_color(
                        color, (0, 0, 0, 0), category=dpg.mvThemeCat_Nodes
                    )
        with dpg.group(
            parent=parent,
            drop_callback=board.on_graph_drop,
            payload_type=PAYLOAD_TYPE,
        ):
            with dpg.node_editor(
                tag=NODE_EDITOR,
                callback=board.on_link,
                delink_callback=board.on_delink,
                minimap=True,
                minimap_location=MINIMAP_LOCATION,
            ):
                dpg.add_node(tag=REF_NODE, label="", pos=(0, 0))
                dpg.bind_item_theme(REF_NODE, ref_theme)
        board.pointer_elsewhere = self._pointer_elsewhere
        board.bind()
        self.subscribe(CANVAS_VIEW, self._on_view)

    # --- the viewed graph (#505, #504) ---

    def viewed_graph(self) -> str:
        """The graph the canvas views."""
        return self.board.viewed_graph()

    def view_graph(self, graph: str, path: Path | None = None) -> bool:
        """Make ``graph`` the viewed graph. True when it is viewed afterwards.

        The one place a view choice lands (``CANVAS:VIEW``). The board
        unsubscribes from the old runner and subscribes to this one; it sends
        nothing on any stream, so nothing starts or stops in any runner. A
        graph that is not running is viewed anyway: the board says so and
        builds nothing until its runner publishes (runner.md, "Viewing a graph
        that is not running"). ``CANVAS:GRAPH`` follows, so the graphs tab and
        the Graph menu see the switch.
        """
        target = Path(path) if path else graph_path_for_name(graph)
        if self.board.viewer is not None:
            if self.board.viewed_graph() == graph and self.board.viewer.link is not None:
                return True
            try:
                self.board.view_graph(graph, target)
            except Exception as exc:  # noqa: BLE001 - a bad name must not kill the UI
                self.publish(STATUS, {"text": f"view {graph}: {exc}", "tone": TONE_WARN})
                return False
            self.publish(STATUS, {"text": f"viewing {graph}", "tone": TONE_OK})
            return True
        try:
            if Path(self.board.graph_path()).resolve() == target.resolve():
                return True
        except OSError:
            pass
        try:
            self.board.load_graph(target)
        except GraphError as exc:
            self.publish(STATUS, {"text": str(exc), "tone": TONE_WARN})
            return False
        except Exception as exc:  # noqa: BLE001 - a bad graph must not kill the UI
            log.exception("Viewing graph %s failed", target)
            self.publish(STATUS, {"text": f"{target.name}: {exc}", "tone": TONE_WARN})
            return False
        self.publish(STATUS, {"text": f"viewing {target.stem}", "tone": TONE_OK})
        return True

    def _on_view(self, fields: Fields) -> None:
        graph = str(fields.get("graph") or "").strip()
        if not graph:
            return
        path = str(fields.get("path") or "").strip()
        self.view_graph(graph, Path(path) if path else None)

    def ready(self) -> None:
        self.board.host_all_members()
        self._board_ready = True

    def on_frame(self, dt: float) -> None:
        self.board.sync_members()
        self.board.tick(dt)

    def on_key(self, key: int) -> None:
        self.board.on_key_press(None, key)

    def on_wheel(self, delta: float) -> None:
        self.board.on_wheel(None, delta)

    def on_pointer_move(self, pointer: Pointer) -> None:
        self.board.track_pointer(pointer)

    def shutdown(self) -> None:
        board = self.board
        try:
            if self.save_on_shutdown and self._board_ready:
                if board.viewer is not None:
                    # Parameters set by actions reach the file on ``save``.
                    board.viewer.save_now()
                else:
                    board.save_graph()
        finally:
            self._board_ready = False
            board.pointer_elsewhere = None
            board.shutdown_bus()
            reset_node_themes()

    def _pointer_elsewhere(self, pointer) -> bool:
        host = self.host
        if host is None:
            return False
        return host.pointer_elsewhere(self.panel_id, (float(pointer[0]), float(pointer[1])))
