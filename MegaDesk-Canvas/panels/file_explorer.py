"""Top panel: brand and graph file ops. Status goes to the bottom strip.

Selecting in the combo loads that graph immediately — the board is what the open
graph says it is. Everything else acts on the open graph. Because any ``.json``
can be selected (the ``…`` button opens a file dialog), every operation reports
:class:`GraphError` on the status line rather than raising into the UI.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import dearpygui.dearpygui as dpg
from megadesk_contracts.chrome import MUTED, PAPER
from megadesk_contracts.panel import TOP, Panel, Pointer
from megadesk_contracts.pubsub import CANVAS_GRAPH, STATUS, TONE_NOTE, TONE_OK, TONE_WARN

from engine.display_engine import DisplayEngine
from engine.graph_model import (
    GRAPH_SUFFIX,
    GraphError,
    graph_choice_label,
    graph_path_for_name,
    graphs_dir,
)

log = logging.getLogger("megadesk.canvas")

GRAPH_BAR_TAG = "graph_bar"
BAR_HEIGHT = 36
GRAPH_MENU = "Graph"
BRAND_TAG = f"{GRAPH_BAR_TAG}::brand"

SELECT_TAG = f"{GRAPH_BAR_TAG}::select"
BROWSE_TAG = f"{GRAPH_BAR_TAG}::browse"
DIALOG_TAG = f"{GRAPH_BAR_TAG}::dialog"
SAVE_TAG = f"{GRAPH_BAR_TAG}::save"
NAME_TAG = f"{GRAPH_BAR_TAG}::name"
SAVE_AS_TAG = f"{GRAPH_BAR_TAG}::save_as"
CAPTURE_TAG = f"{GRAPH_BAR_TAG}::capture"
DELETE_TAG = f"{GRAPH_BAR_TAG}::delete"

# Dear ImGui's small combo popup shows at most four rows. The list is an ImGui
# popup, so its height is CalcMaxPopupHeightFromItemCount on the global theme:
# font_body 16, ItemSpacing.y 5, WindowPadding.y 8.
_GRAPH_SELECT_ROWS = 4
_GRAPH_SELECT_FONT = 16.0
_GRAPH_SELECT_SPACING = 5.0
_GRAPH_SELECT_PAD = 8.0


class FileExplorerPanel(Panel):
    """The graph chrome above the Catalog and the board."""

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
        dpg.add_menu_item(label="Save", parent=graph, callback=self._on_save)
        dpg.add_menu_item(label="Save as", parent=graph, callback=self._on_save_as)
        dpg.add_menu_item(
            label="Capture parameters", parent=graph, callback=self._on_capture
        )
        dpg.add_menu_item(label="Delete graph", parent=graph, callback=self._on_delete)

    def build(self, parent: str) -> None:
        with dpg.group(horizontal=True, parent=parent):
            dpg.add_text("MEGADESK", tag=BRAND_TAG, color=PAPER)
            if dpg.does_item_exist("font_title"):
                dpg.bind_item_font(BRAND_TAG, "font_title")
            dpg.add_text("  infinite canvas", color=MUTED)
            dpg.add_spacer(width=18)
            dpg.add_combo(
                tag=SELECT_TAG,
                items=[],
                width=132,
                height_mode=dpg.mvComboHeight_Small,
                callback=self._on_select,
            )
            dpg.add_button(label="…", width=24, tag=BROWSE_TAG, callback=self._on_browse)
            with dpg.tooltip(BROWSE_TAG):
                dpg.add_text("open any .json as a graph")
            dpg.add_button(label="save", width=44, tag=SAVE_TAG, callback=self._on_save)
            dpg.add_input_text(
                tag=NAME_TAG,
                width=88,
                hint="new name",
                on_enter=True,
                callback=self._on_save_as,
            )
            dpg.add_button(
                label="save as", width=56, tag=SAVE_AS_TAG, callback=self._on_save_as
            )
            dpg.add_button(
                label="capture", width=58, tag=CAPTURE_TAG, callback=self._on_capture
            )
            with dpg.tooltip(CAPTURE_TAG):
                dpg.add_text("store current sub-GUI values and cables in the graph")
            dpg.add_button(
                label="delete", width=48, tag=DELETE_TAG, callback=self._on_delete
            )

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

        self.subscribe(CANVAS_GRAPH, lambda _fields: self.refresh())
        self.refresh()

    # --- state ---

    def refresh(self) -> None:
        """Re-read the graphs directory and mirror which graph is open."""
        if not dpg.does_item_exist(SELECT_TAG):
            return
        self._by_label = {}
        for path in self.board.graph_choices():
            self._by_label[graph_choice_label(path)] = path
        current = self.board.graph_path()
        dpg.configure_item(SELECT_TAG, items=sorted(self._by_label))
        dpg.set_value(SELECT_TAG, graph_choice_label(current))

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

    # --- the graph list hangs over the board ---

    def blocks_pointer(self, pointer: Pointer) -> bool:
        popup = self._graph_select_popup_rect()
        if popup is None:
            return False
        left, top, right, bottom = popup
        x, y = pointer
        return left <= x <= right and top <= y <= bottom

    def _graph_select_popup_rect(self):
        """Viewport rect of the open graph dropdown, or None when it is closed.

        Dear PyGui draws the combo list as an ImGui popup, not as a child of
        ``graph_bar``. While that popup is open the combo's rect collapses to
        a zero-height line along the button's bottom edge; the list hangs
        below it, over the canvas.
        """
        if not dpg.does_item_exist(SELECT_TAG):
            return None
        try:
            state = dpg.get_item_state(SELECT_TAG) or {}
        except Exception:
            return None
        rect_min = state.get("rect_min")
        rect_max = state.get("rect_max")
        if not rect_min or not rect_max or len(rect_min) < 2 or len(rect_max) < 2:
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
            cfg = dpg.get_item_configuration(SELECT_TAG) or {}
        except Exception:
            return _GRAPH_SELECT_ROWS
        items = cfg.get("items")
        if not isinstance(items, (list, tuple)):
            return _GRAPH_SELECT_ROWS
        return max(0, min(len(items), _GRAPH_SELECT_ROWS))

    # --- callbacks ---

    def _load(self, path: Path) -> None:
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

    def _on_select(self, sender=None, app_data=None, user_data=None) -> None:
        label = str(app_data or dpg.get_value(SELECT_TAG) or "")
        path = self._by_label.get(label)
        if path is None:
            return
        if path == self.board.graph_path():
            return
        self._load(path)

    def _on_browse(self, sender=None, app_data=None, user_data=None) -> None:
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

    def _on_save(self, sender=None, app_data=None, user_data=None) -> None:
        try:
            self.board.save_graph()
        except (GraphError, OSError) as exc:
            self._status(str(exc), TONE_WARN)
            return
        cables = len(self.board.model.connections)
        if cables:
            self._status(f"saved {self._member_count()} nodes, {cables} cables", TONE_OK)
        else:
            self._status(f"saved {self._member_count()} nodes", TONE_OK)

    def _on_save_as(self, sender=None, app_data=None, user_data=None) -> None:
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
        self._status(f"saved {path.stem}", TONE_OK)

    def _on_capture(self, sender=None, app_data=None, user_data=None) -> None:
        try:
            captured = self.board.capture_parameters()
        except (GraphError, OSError) as exc:
            self._status(str(exc), TONE_WARN)
            return
        params = sum(len(values) for values in captured.values())
        cables = len(self.board.model.connections)
        if not params and not cables:
            self._status("nothing to capture", TONE_NOTE)
            return
        parts = []
        if params:
            parts.append(f"{params} parameter(s)")
        if cables:
            parts.append(f"{cables} cable(s)")
        self._status(f"captured {', '.join(parts)}", TONE_OK)

    def _on_delete(self, sender=None, app_data=None, user_data=None) -> None:
        deleted = self.board.graph_path()
        try:
            self.board.delete_graph()
        except (GraphError, OSError) as exc:
            self._status(str(exc), TONE_WARN)
            return
        self._status(f"deleted {deleted.stem}", TONE_OK)
