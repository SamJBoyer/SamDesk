"""SamDesk operator app — the SamDesk Engine hosting the canvas panels.

This is the composition root: the engine never imports a panel, so this module
picks the panels, hands them to :class:`samdesk_engine.Engine`, and runs it.
"""

from __future__ import annotations

import logging
import os

from samdesk_contracts import ENV_SOURCE_ROOT, resolve_source_root
from samdesk_contracts.secret_store import load_desktop_environment
from samdesk_contracts.secrets import redact_log_handlers
from samdesk_engine import VIEW_MENU, Engine, display
from samdesk_ui.panel import Panel

from samdesk_canvas.board import theme
from samdesk_canvas.board.graph_model import GraphError, GraphModel, remember_last_graph
from samdesk_canvas.board.samdesk_registry import discover_samdesk_frontends
from samdesk_canvas.panels.canvas import CanvasPanel
from samdesk_canvas.panels.catalog import CatalogPanel
from samdesk_canvas.panels.file_explorer import GRAPH_MENU, FileExplorerPanel
from samdesk_canvas.panels.status import StatusPanel
from samdesk_canvas.panels.supervisor import SupervisorPanel

TITLE = "SAMDESK"


def setup_theme() -> None:
    """Fonts and the global theme, run once the DPG context exists."""
    theme.reset_node_themes()
    theme.bind_ui_fonts()
    theme.apply_global_theme()


def default_panels(
    model: GraphModel,
    *,
    supervisor_panel: bool = True,
    graph_bar: bool = True,
    save_on_shutdown: bool = False,
    local_logic: bool = False,
) -> list[Panel]:
    """Top file explorer, left catalog, center canvas, right supervisor, bottom status.

    ``local_logic`` is the legacy board that hosts node logic in this process
    (the test harness's node-logic tests, until wave 5); the operator app's
    board is always a viewer of the selected graph's runner.
    """
    canvas = CanvasPanel(model, save_on_shutdown=save_on_shutdown, local_logic=local_logic)
    panels: list[Panel] = []
    if graph_bar:
        panels.append(FileExplorerPanel(canvas.board))
    panels.extend([CatalogPanel(), canvas])
    if supervisor_panel:
        panels.append(SupervisorPanel())
    panels.append(StatusPanel())
    return panels


def make_engine(
    model: GraphModel,
    *,
    width: int = 1280,
    height: int = 800,
    viewport_pos: tuple[int, int] | None = None,
    supervisor_panel: bool = True,
    graph_bar: bool = True,
    fill_display: bool | None = None,
    start_supervisor: bool = False,
    save_on_shutdown: bool = False,
    start_mcp: bool | None = None,
    mcp_port: int | None = None,
    local_logic: bool = False,
) -> Engine:
    """The operator app's engine, not yet booted."""
    return Engine(
        default_panels(
            model,
            supervisor_panel=supervisor_panel,
            graph_bar=graph_bar,
            save_on_shutdown=save_on_shutdown,
            local_logic=local_logic,
        ),
        title=TITLE,
        width=width,
        height=height,
        viewport_pos=viewport_pos,
        fill_display=fill_display,
        menus=(GRAPH_MENU, VIEW_MENU),
        setup_theme=setup_theme,
        start_supervisor=start_supervisor,
        start_mcp=start_mcp,
        mcp_port=mcp_port,
    )


def build_canvas(model: GraphModel, **kwargs) -> Engine:
    """Boot the operator app for ``model`` and return its engine.

    Everything up to (but excluding) the frame loop. Callers own discovery,
    ``model.load()``, stepping, and ``engine.shutdown()``. ``viewport_pos``
    pins a harnessed viewport on the framebuffer; it is still shown, since a
    minimized viewport renders nothing. The board is
    ``engine.panel("canvas").board``.
    """
    return make_engine(model, **kwargs).boot()


def load_boot_graph(model: GraphModel, log: logging.Logger) -> bool:
    """Load the boot graph and record it. False when the file was refused.

    A refused file leaves the board empty, so the model stops saving that
    path: the autosave on exit would otherwise replace the operator's graph
    with an empty one. Opening another graph or Save As re-enables saving.
    """
    try:
        model.load()
        remember_last_graph(model.path)
    except GraphError as exc:
        # Start empty rather than not at all: the file explorer can pick another file.
        log.error(
            "Graph %s not loaded: %s; it will not be saved over until another "
            "graph is opened or it is saved under a new name",
            model.path,
            exc,
        )
        model.block_saves(str(exc))
        return False
    return True


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    redact_log_handlers()
    log = logging.getLogger("samdesk.canvas")
    # Pin the source tree for the Supervisor and every back-end it spawns.
    os.environ[ENV_SOURCE_ROOT] = str(resolve_source_root())
    # On the desktop nothing stands between the operator and this process, so
    # it opens the store itself. In the container the launcher already has.
    for note in load_desktop_environment():
        log.info(note)
    discover_samdesk_frontends()

    model = GraphModel()
    width, height = display.viewport_size()
    engine = make_engine(
        model,
        width=width,
        height=height,
        start_supervisor=True,
        save_on_shutdown=True,
    )
    # SIGTERM (docker compose down) asks the frame loop to stop, so the Engine
    # shuts down in order and supervisor.md records the back-ends it stops.
    engine.install_signal_handlers()
    # Supervisor first, so the graph's BE LAUNCHREQUESTs find it, and so a
    # graph that fails to load is recorded in canvas.md.
    engine.start_services()
    load_boot_graph(model, log)
    engine.run()


if __name__ == "__main__":
    main()
