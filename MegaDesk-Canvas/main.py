"""MegaDesk canvas — Dear PyGui node_editor hosting a graph of MegaDesk FE nodes."""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path

import dearpygui.dearpygui as dpg
from megadesk_contracts import (
    ENV_CANVAS_ROOT,
    dev_flush_mode_enabled,
    ensure_supervisor_running,
    flush_live_redis,
    frame_pump,
)
from megadesk_contracts.chrome import HINT
from megadesk_contracts.log_session import attach_log_session, session_log_path

from engine import display, theme
from engine.display_engine import (
    CATALOG_BODY_TAG,
    CATALOG_TOGGLE_LABEL,
    CATALOG_TOGGLE_TAG,
    CATALOG_WIDTH,
    CANVAS_BODY_TAG,
    EDITOR_HOST_TAG,
    GRAPH_WINDOW,
    MINIMAP_LOCATION,
    NODE_EDITOR,
    PAYLOAD_TYPE,
    PANE_HEADER_HEIGHT,
    REF_NODE,
    SIDEBAR_TAG,
    SUPERVISOR_BODY_TAG,
    SUPERVISOR_PANEL_TAG,
    SUPERVISOR_TOGGLE_LABEL,
    SUPERVISOR_TOGGLE_TAG,
    SUPERVISOR_WIDTH,
    BOTTOM_BAR_TAG,
    DisplayEngine,
)
from engine.graph_bar import BAR_HEIGHT, GRAPH_BAR_TAG, build_graph_bar
from engine.graph_model import GraphError, GraphModel, remember_last_graph
from engine.megadesk_registry import discover_megadesk_frontends
from supervisor.panel import build_supervisor_panel, show_logs_for_canvas_node


def build_canvas(
    model: GraphModel,
    *,
    width: int = 1280,
    height: int = 800,
    viewport_pos: tuple[int, int] | None = None,
    supervisor_panel: bool = True,
    graph_bar: bool = True,
    fill_display: bool | None = None,
) -> DisplayEngine:
    """Construct the canvas UI for ``model`` and return its engine.

    Everything from ``create_context()`` up to (but excluding) the render loop.
    Callers own discovery, ``model.load()``, the loop, and ``destroy_context()``.
    ``viewport_pos`` pins a harnessed viewport on the framebuffer. It must
    still be shown, since a minimized viewport renders nothing.
    """
    engine = DisplayEngine(model)
    engine.supervisor_enabled = supervisor_panel
    if fill_display is None:
        fill_display = display.should_fill_display() and viewport_pos is None
    engine.fill_display = bool(fill_display)

    dpg.create_context()
    dpg.configure_app(anti_aliased_lines=True, anti_aliased_fill=True)
    theme.reset_node_themes()
    theme.bind_ui_fonts()
    theme.apply_global_theme()

    with dpg.handler_registry():
        dpg.add_key_press_handler(callback=engine.on_key_press)
        dpg.add_mouse_move_handler(callback=engine.on_pointer_move)
        dpg.add_mouse_wheel_handler(callback=engine.on_wheel)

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
                dpg.add_theme_color(color, (0, 0, 0, 0), category=dpg.mvThemeCat_Nodes)

    with dpg.window(
        label="MEGADESK",
        tag=GRAPH_WINDOW,
        no_title_bar=True,
        no_move=True,
        no_resize=True,
        no_bring_to_front_on_focus=True,
        no_scrollbar=True,
        no_scroll_with_mouse=True,
        pos=(0, 0),
        width=width,
        height=height,
    ):
        with dpg.menu_bar():
            with dpg.menu(label="Graph"):
                dpg.add_menu_item(
                    label="Save",
                    callback=lambda: engine.graph_bar and engine.graph_bar._on_save(),
                )
                dpg.add_menu_item(
                    label="Save as",
                    callback=lambda: engine.graph_bar and engine.graph_bar._on_save_as(),
                )
                dpg.add_menu_item(
                    label="Capture parameters",
                    callback=lambda: engine.graph_bar and engine.graph_bar._on_capture(),
                )
                dpg.add_menu_item(
                    label="Delete graph",
                    callback=lambda: engine.graph_bar and engine.graph_bar._on_delete(),
                )
                dpg.add_separator()
                dpg.add_menu_item(label="Rewire demo patch", callback=engine.rewire_demo)
                dpg.add_menu_item(label="Clear cables", callback=engine.clear_cables)
                dpg.add_separator()
                dpg.add_menu_item(label="Quit", callback=lambda: dpg.stop_dearpygui())
            with dpg.menu(label="View"):
                dpg.add_menu_item(label="Catalog", callback=engine.toggle_catalog)
                dpg.add_menu_item(
                    label="Supervisor", callback=engine.toggle_supervisor
                )
                dpg.add_menu_item(label="Minimap", callback=engine.toggle_minimap)

        if graph_bar:
            dpg.add_child_window(
                tag=GRAPH_BAR_TAG,
                height=BAR_HEIGHT,
                border=False,
                no_scrollbar=True,
            )
        dpg.add_separator()
        stage_w = max(
            160,
            width
            - CATALOG_WIDTH
            - (SUPERVISOR_WIDTH if supervisor_panel else 0)
            - 48,
        )
        with dpg.group(horizontal=True, tag=CANVAS_BODY_TAG):
            with dpg.child_window(
                tag=SIDEBAR_TAG,
                width=CATALOG_WIDTH,
                border=False,
                no_scrollbar=True,
            ):
                dpg.add_button(
                    tag=CATALOG_TOGGLE_TAG,
                    label=CATALOG_TOGGLE_LABEL,
                    width=-1,
                    height=PANE_HEADER_HEIGHT,
                    callback=lambda: engine.toggle_catalog(),
                )
                dpg.add_child_window(
                    tag=CATALOG_BODY_TAG,
                    width=-1,
                    height=-1,
                    border=False,
                    no_scrollbar=False,
                )
            with dpg.child_window(
                tag=EDITOR_HOST_TAG,
                width=stage_w,
                border=False,
                no_scrollbar=True,
                no_scroll_with_mouse=True,
            ):
                with dpg.group(
                    drop_callback=engine.on_graph_drop,
                    payload_type=PAYLOAD_TYPE,
                ):
                    with dpg.node_editor(
                        tag=NODE_EDITOR,
                        callback=engine.on_link,
                        delink_callback=engine.on_delink,
                        minimap=True,
                        minimap_location=MINIMAP_LOCATION,
                    ):
                        dpg.add_node(tag=REF_NODE, label="", pos=(0, 0))
                        dpg.bind_item_theme(REF_NODE, ref_theme)
            if supervisor_panel:
                with dpg.child_window(
                    tag=SUPERVISOR_PANEL_TAG,
                    width=SUPERVISOR_WIDTH,
                    border=False,
                    no_scrollbar=True,
                ):
                    dpg.add_button(
                        tag=SUPERVISOR_TOGGLE_TAG,
                        label=SUPERVISOR_TOGGLE_LABEL,
                        width=-1,
                        height=PANE_HEADER_HEIGHT,
                        callback=lambda: engine.toggle_supervisor(),
                    )
                    dpg.add_child_window(
                        tag=SUPERVISOR_BODY_TAG,
                        width=-1,
                        height=-1,
                        border=False,
                        no_scrollbar=False,
                    )
        dpg.bind_item_theme(SIDEBAR_TAG, theme.PANE_RAIL_THEME)
        dpg.bind_item_theme(CATALOG_TOGGLE_TAG, theme.PANE_TOGGLE_THEME)
        if supervisor_panel:
            dpg.bind_item_theme(SUPERVISOR_PANEL_TAG, theme.PANE_RAIL_THEME)
            dpg.bind_item_theme(SUPERVISOR_TOGGLE_TAG, theme.PANE_TOGGLE_THEME)
        dpg.add_separator()
        with dpg.group(horizontal=True, tag=BOTTOM_BAR_TAG):
            dpg.add_spacer(width=1)

    viewport_kwargs: dict[str, object] = {}
    if viewport_pos is not None:
        viewport_kwargs = {"x_pos": int(viewport_pos[0]), "y_pos": int(viewport_pos[1])}
    elif engine.fill_display:
        viewport_kwargs = {"x_pos": 0, "y_pos": 0}
    dpg.create_viewport(
        title="MEGADESK  ·  infinite canvas",
        width=width,
        height=height,
        decorated=not engine.fill_display and _viewport_decorated(),
        **viewport_kwargs,
    )
    dpg.setup_dearpygui()
    dpg.show_viewport()
    if engine.fill_display:
        dpg.set_viewport_pos([0, 0])
        engine.display_size = (width, height)
    dpg.set_primary_window(GRAPH_WINDOW, True)

    engine.build_sidebar()
    if graph_bar:
        build_graph_bar(engine, GRAPH_BAR_TAG)
    if dpg.does_item_exist(BOTTOM_BAR_TAG):
        dpg.add_spacer(width=24, parent=BOTTOM_BAR_TAG)
        dpg.add_text(
            "del cut  ·  wheel zoom  ·  drag catalog onto the graph  ·  middle-drag pan",
            parent=BOTTOM_BAR_TAG,
            color=HINT,
        )
    if supervisor_panel:
        engine.on_member_selected = show_logs_for_canvas_node
        build_supervisor_panel(SUPERVISOR_BODY_TAG)
    engine.on_viewport_resize()
    engine.bind()
    engine.host_all_members()

    def _on_resize(*_args: object) -> None:
        engine.on_viewport_resize()

    dpg.set_viewport_resize_callback(_on_resize)
    return engine


def _env_flag(name: str, default: bool) -> bool:
    raw = (os.environ.get(name) or "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return default


def _viewport_decorated() -> bool:
    """OS window chrome. Selkies / Xvfb sets MEGADESK_VIEWPORT_DECORATED=0."""
    return _env_flag("MEGADESK_VIEWPORT_DECORATED", True)


def _attach_canvas_log_file(log: logging.Logger) -> None:
    """Append canvas diagnostics to the current Supervisor session's canvas.md."""
    try:
        attach_log_session()
        path = session_log_path("canvas")
        handler = logging.FileHandler(path, encoding="utf-8", errors="replace")
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        logging.getLogger().addHandler(handler)
        log.info("Canvas log %s", path)
    except Exception:
        log.exception("Could not attach canvas.md")


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    log = logging.getLogger("megadesk.canvas")
    os.environ[ENV_CANVAS_ROOT] = str(Path(__file__).resolve().parent)
    discover_megadesk_frontends()

    # Supervisor BE is canvas-owned — start before the UI so LAUNCHREQUEST works.
    # Log session is Supervisor-generation scoped; reopen does not rotate files.
    # DEV_FLUSH_MODE (default off) empties Redis first so the new supervisor
    # recreates consumer groups and SUPERVISOR:ALIVE / SINGLETON on a fresh DB.
    if dev_flush_mode_enabled():
        log.warning("DEV_FLUSH_MODE: flushing Redis")
        try:
            flush_live_redis()
        except Exception:
            log.exception("DEV_FLUSH_MODE: Redis flush failed")
    if not ensure_supervisor_running():
        log.error("Supervisor BE failed to start (see Logs/CURRENT → supervisor.md)")
    _attach_canvas_log_file(log)

    model = GraphModel()
    try:
        model.load()
        remember_last_graph(model.path)
    except GraphError as exc:
        # Start empty rather than not at all: the graph bar can pick another file.
        log.error("Graph %s not loaded: %s", model.path, exc)

    width, height = display.viewport_size()
    engine = build_canvas(model, width=width, height=height)

    # Xvfb has no vsync; the container sets MEGADESK_FRAME_PACE_MS so software
    # GL does not spin a core. Unset on a native desktop (DPG vsync works there).
    try:
        pace_ms = int((os.environ.get("MEGADESK_FRAME_PACE_MS") or "0").strip() or "0")
    except ValueError:
        pace_ms = 0
    pace = max(pace_ms, 0) / 1000.0

    while dpg.is_dearpygui_running():
        engine.sync_members()
        dpg.render_dearpygui_frame()
        if pace:
            time.sleep(pace)

    engine.save_graph()
    if engine.graph_bar is not None:
        engine.graph_bar.shutdown()
    engine.shutdown_bus()
    frame_pump.reset()
    theme.reset_node_themes()
    dpg.destroy_context()


if __name__ == "__main__":
    main()
