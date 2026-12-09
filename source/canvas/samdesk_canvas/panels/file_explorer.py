"""Top panel: the brand. Graph file ops live on the Graph menu.

Open Graph asks for any ``.json``. The Graphs submenu lists the graphs home.
Save, Save As, and Delete act on the open graph. New Graph creates the next
free ``untitled`` file and opens it. Every operation reports :class:`GraphError`
on the status line rather than raising into the UI.

Since #504 the board is a viewer of the graph's runner: Open and New are the
human's lifecycle actions (``lifecycle start``, then view the graph), Save is a
``save`` design command, Save As writes a copy that is not started, and Delete
stops the graph before deleting its file. Each runs on a worker; the board
reports the outcome on the status line when it arrives.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts.chrome import PAPER
from samdesk_ui.panel import TOP, Panel
from samdesk_contracts.pubsub import CANVAS_GRAPH, STATUS, TONE_NOTE, TONE_OK, TONE_WARN

from samdesk_canvas.board.display_engine import DisplayEngine
from samdesk_canvas.board.graph_model import (
    GRAPH_SUFFIX,
    GraphError,
    graph_choice_label,
    graph_path_for_name,
    graphs_dir,
)
from samdesk_canvas.hotkeys import dispatch

log = logging.getLogger("samdesk.canvas")

GRAPH_BAR_TAG = "graph_bar"
BAR_HEIGHT = 36
GRAPH_MENU = "Graph"
BRAND_TAG = f"{GRAPH_BAR_TAG}::brand"

NEW_TAG = f"{GRAPH_BAR_TAG}::new"
OPEN_TAG = f"{GRAPH_BAR_TAG}::open"
GRAPH_LIST_MENU = f"{GRAPH_BAR_TAG}::graphs"
DIALOG_TAG = f"{GRAPH_BAR_TAG}::dialog"
SAVE_TAG = f"{GRAPH_BAR_TAG}::save"
NAME_TAG = f"{GRAPH_BAR_TAG}::name"
SAVE_AS_TAG = f"{GRAPH_BAR_TAG}::save_as"
SAVE_AS_WINDOW = f"{GRAPH_BAR_TAG}::save_as_window"
SAVE_AS_OK = f"{GRAPH_BAR_TAG}::save_as_ok"
DELETE_TAG = f"{GRAPH_BAR_TAG}::delete"


class FileExplorerPanel(Panel):
    """The brand row, and the Graph menu that owns the open file."""

    panel_id = "files"
    slot = TOP
    tag = GRAPH_BAR_TAG
    size = BAR_HEIGHT

    def __init__(self, board: DisplayEngine) -> None:
        super().__init__()
        self.board = board
        self._by_label: dict[str, Path] = {}

    # --- build ---

    def build_menus(self) -> None:
        graph = self.host.menu(GRAPH_MENU)
        dpg.add_menu_item(
            label="New Graph", parent=graph, tag=NEW_TAG, callback=self._on_new
        )
        dpg.add_menu_item(
            label="Open Graph…", parent=graph, tag=OPEN_TAG, callback=self._on_open
        )
        dpg.add_menu(label="Graphs", parent=graph, tag=GRAPH_LIST_MENU)
        dpg.add_separator(parent=graph)
        dpg.add_menu_item(
            label="Save",
            parent=graph,
            tag=SAVE_TAG,
            shortcut="Ctrl+S",
            callback=self._on_save,
        )
        dpg.add_menu_item(
            label="Save As…", parent=graph, tag=SAVE_AS_TAG, callback=self._on_save_as
        )
        dpg.add_menu_item(
            label="Delete Graph", parent=graph, tag=DELETE_TAG, callback=self._on_delete
        )

    def build(self, parent: str) -> None:
        with dpg.group(horizontal=True, parent=parent):
            dpg.add_text("SAMDESK", tag=BRAND_TAG, color=PAPER)
            if dpg.does_item_exist("font_title"):
                dpg.bind_item_font(BRAND_TAG, "font_title")

        with dpg.file_dialog(
            tag=DIALOG_TAG,
            show=False,
            directory_selector=False,
            width=560,
            height=380,
            default_path=self._dialog_default_path(),
            callback=self._on_dialog_pick,
        ):
            dpg.add_file_extension(GRAPH_SUFFIX)

        with dpg.window(
            label="Save Graph As",
            tag=SAVE_AS_WINDOW,
            modal=True,
            show=False,
            no_resize=True,
            no_collapse=True,
            width=320,
            height=110,
        ):
            dpg.add_input_text(
                tag=NAME_TAG,
                hint="graph name",
                width=296,
                on_enter=True,
                callback=self._confirm_save_as,
            )
            with dpg.group(horizontal=True):
                dpg.add_button(
                    label="Save", width=72, tag=SAVE_AS_OK, callback=self._confirm_save_as
                )
                dpg.add_button(label="Cancel", width=72, callback=self._cancel_save_as)

        self.subscribe(CANVAS_GRAPH, lambda _fields: self.refresh())
        self.refresh()

    # --- state ---

    def refresh(self) -> None:
        """Re-read the graphs directory into the Graphs menu."""
        self._by_label = {}
        for path in self.board.graph_choices():
            self._by_label[graph_choice_label(path)] = path
        if not dpg.does_item_exist(GRAPH_LIST_MENU):
            return
        dpg.delete_item(GRAPH_LIST_MENU, children_only=True)
        current = graph_choice_label(self.board.graph_path())
        for label in sorted(self._by_label):
            dpg.add_menu_item(
                label=label,
                parent=GRAPH_LIST_MENU,
                check=True,
                default_value=label == current,
                callback=self._on_menu_graph,
                user_data=label,
            )

    def _dialog_default_path(self) -> str:
        """Open the file dialog in the graphs home, including a fenced root."""
        home = graphs_dir()
        if home.is_dir():
            return str(home)
        return str(Path.cwd())

    def _status(self, text: str, tone: str = TONE_NOTE) -> None:
        self.publish(STATUS, {"text": text, "tone": tone})

    def _member_count(self) -> int:
        return len(self.board.model.members)

    # --- callbacks ---

    def _load(self, path: Path) -> None:
        if getattr(self.board, "viewer", None) is not None:
            # Open: start the graph's runner, then view it (the board reports).
            try:
                self.board.load_graph(path)
            except GraphError as exc:
                self._status(str(exc), TONE_WARN)
            except Exception as exc:  # noqa: BLE001 - a bad graph must not kill the UI
                log.exception("Opening graph %s failed", path)
                self._status(f"{path.name}: {exc}", TONE_WARN)
            self.refresh()
            return
        try:
            self.board.load_graph(path)
        except GraphError as exc:
            self._status(str(exc), TONE_WARN)
            self.refresh()
            return
        except Exception as exc:  # noqa: BLE001 - a bad graph must not kill the UI
            log.exception("Loading graph %s failed", path)
            self._status(f"{path.name}: {exc}", TONE_WARN)
            self.refresh()
            return
        cables = len(self.board.model.connections)
        if cables:
            self._status(f"{self._member_count()} nodes, {cables} cables seated", TONE_OK)
        else:
            self._status(f"{self._member_count()} nodes seated", TONE_OK)

    def _on_menu_graph(self, sender=None, app_data=None, user_data=None) -> None:
        label = str(user_data or "")
        path = self._by_label.get(label)
        if path is None or path == self.board.graph_path():
            self.refresh()
            return
        self._load(path)

    def _on_open(self, sender=None, app_data=None, user_data=None) -> None:
        dpg.show_item(DIALOG_TAG)

    def _on_dialog_pick(self, sender=None, app_data=None, user_data=None) -> None:
        selected: Optional[str] = None
        if isinstance(app_data, dict):
            selected = app_data.get("file_path_name") or None
            if not selected:
                selections = app_data.get("selections") or {}
                if selections:
                    selected = next(iter(selections.values()))
        if not selected:
            return
        self._load(Path(selected))

    def on_key(self, key) -> None:
        dispatch(key, self._on_save)

    def _on_new(self, sender=None, app_data=None, user_data=None) -> None:
        root = graphs_dir()
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._status(str(exc), TONE_WARN)
            return
        path = graph_path_for_name("untitled")
        number = 2
        while path.exists():
            path = graph_path_for_name(f"untitled-{number}")
            number += 1
            if number > 1000:
                self._status("could not name a new graph", TONE_WARN)
                return
        try:
            self.board.new_graph(path)
        except (GraphError, OSError) as exc:
            self._status(str(exc), TONE_WARN)
            return
        if getattr(self.board, "viewer", None) is None:
            self._status(f"new {path.stem}", TONE_OK)

    def _on_save(self, sender=None, app_data=None, user_data=None) -> None:
        try:
            self.board.save_graph()
        except (GraphError, OSError) as exc:
            self._status(str(exc), TONE_WARN)
            return
        if getattr(self.board, "viewer", None) is not None:
            return  # the runner writes the file; the board reports when it has
        params = sum(
            len(member.parameters) for member in self.board.model.members.values()
        )
        cables = len(self.board.model.connections)
        detail = f"{self._member_count()} nodes"
        if params:
            detail += f", {params} parameters"
        if cables:
            detail += f", {cables} cables"
        self._status(f"saved {detail}", TONE_OK)

    def _on_save_as(self, sender=None, app_data=None, user_data=None) -> None:
        if dpg.does_item_exist(NAME_TAG):
            dpg.set_value(NAME_TAG, self.board.graph_path().stem)
        if dpg.does_item_exist(SAVE_AS_WINDOW):
            dpg.show_item(SAVE_AS_WINDOW)
            try:
                dpg.focus_item(NAME_TAG)
            except Exception:  # noqa: BLE001 - focus is convenience, not the save
                pass

    def _cancel_save_as(self, sender=None, app_data=None, user_data=None) -> None:
        if dpg.does_item_exist(SAVE_AS_WINDOW):
            dpg.hide_item(SAVE_AS_WINDOW)

    def _confirm_save_as(self, sender=None, app_data=None, user_data=None) -> None:
        name = str(dpg.get_value(NAME_TAG) or "").strip()
        if not name:
            self._status("name a graph first", TONE_WARN)
            return
        path = graph_path_for_name(name)
        try:
            self.board.save_graph_as(path)
        except (GraphError, OSError) as exc:
            self._status(str(exc), TONE_WARN)
            return
        dpg.set_value(NAME_TAG, "")
        self._cancel_save_as()
        if getattr(self.board, "viewer", None) is None:
            self._status(f"saved {path.stem}", TONE_OK)

    def _on_delete(self, sender=None, app_data=None, user_data=None) -> None:
        deleted = self.board.graph_path()
        try:
            self.board.delete_graph()
        except (GraphError, OSError) as exc:
            self._status(str(exc), TONE_WARN)
            return
        if getattr(self.board, "viewer", None) is None:
            self._status(f"deleted {deleted.stem}", TONE_OK)
