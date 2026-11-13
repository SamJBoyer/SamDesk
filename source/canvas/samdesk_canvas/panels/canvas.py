"""Center panel: the node_editor board that hosts SamDesk FE nodes.

The board itself is :class:`DisplayEngine` (``self.board``); this panel wires it
into the engine's frame, input, and menus.
"""

from __future__ import annotations

import dearpygui.dearpygui as dpg
from samdesk_ui.panel import CENTER, Panel, Pointer

from samdesk_canvas.board.display_engine import (
    EDITOR_HOST_TAG,
    MINIMAP_LOCATION,
    NODE_EDITOR,
    PAYLOAD_TYPE,
    REF_NODE,
    DisplayEngine,
)
from samdesk_canvas.board.graph_model import GraphModel
from samdesk_canvas.board.theme import reset_node_themes

GRAPH_MENU = "Graph"
VIEW_MENU = "View"


class CanvasPanel(Panel):
    panel_id = "canvas"
    slot = CENTER
    tag = EDITOR_HOST_TAG

    def __init__(self, model: GraphModel, *, save_on_shutdown: bool = False) -> None:
        """``save_on_shutdown`` writes the open graph when the engine stops.
        The operator app sets it; harnesses leave it off.
        """
        super().__init__()
        self.board = DisplayEngine(model)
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
