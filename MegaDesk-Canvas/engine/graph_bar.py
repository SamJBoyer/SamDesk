"""Top HUD: brand, LIVE, graph file ops. Status lives on the bottom strip.

Selecting in the combo loads that graph immediately — the board is what the open
graph says it is. Everything else acts on the open graph. Because any ``.json``
can be selected (the ``…`` button opens a file dialog), every operation reports
:class:`GraphError` into the bar's status text rather than raising into the UI.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Optional

import dearpygui.dearpygui as dpg
from megadesk_contracts import SupervisorClient, frame_pump
from megadesk_contracts.chrome import COLOR, GATE, MUTED, PAPER, SIGNAL, STATUS_WARN

from engine.display_engine import DisplayEngine
from engine.graph_model import GRAPH_SUFFIX, GRAPHS_DIR, GraphError, graph_path_for_name
from engine.theme import LIVE_BTN_THEME

log = logging.getLogger("megadesk.canvas")

GRAPH_BAR_TAG = "graph_bar"
BAR_HEIGHT = 36
BRAND_TAG = f"{GRAPH_BAR_TAG}::brand"
LIVE_TAG = f"{GRAPH_BAR_TAG}::live"
STATS_TAG = f"{GRAPH_BAR_TAG}::stats"

SELECT_TAG = f"{GRAPH_BAR_TAG}::select"
BROWSE_TAG = f"{GRAPH_BAR_TAG}::browse"
DIALOG_TAG = f"{GRAPH_BAR_TAG}::dialog"
SAVE_TAG = f"{GRAPH_BAR_TAG}::save"
NAME_TAG = f"{GRAPH_BAR_TAG}::name"
SAVE_AS_TAG = f"{GRAPH_BAR_TAG}::save_as"
CAPTURE_TAG = f"{GRAPH_BAR_TAG}::capture"
DELETE_TAG = f"{GRAPH_BAR_TAG}::delete"
STATUS_TAG = f"{GRAPH_BAR_TAG}::status"

_STATUS_POLL_S = 1.0


class GraphBar:
    """The graph chrome above the Catalog and the graph editor."""

    def __init__(self, engine: DisplayEngine) -> None:
        self.engine = engine
        self._by_label: dict[str, Path] = {}
        self._client: Optional[SupervisorClient] = None
        self._last_poll = 0.0
        self._live = False
        self._frame_registered = False

    # --- build ---

    def build(self, parent: str) -> None:
        with dpg.group(horizontal=True, parent=parent):
            dpg.add_text("MEGADESK", tag=BRAND_TAG, color=PAPER)
            if dpg.does_item_exist("font_title"):
                dpg.bind_item_font(BRAND_TAG, "font_title")
            dpg.add_text("  infinite canvas", color=MUTED)
            dpg.add_spacer(width=18)
            dpg.add_button(label="  LIVE  ", tag=LIVE_TAG, callback=self._on_live)
            if dpg.does_item_exist(LIVE_BTN_THEME):
                dpg.bind_item_theme(LIVE_TAG, LIVE_BTN_THEME)
            dpg.add_text("  gate", color=GATE)
            dpg.add_text("·", color=MUTED)
            dpg.add_text("factory", color=SIGNAL)
            dpg.add_text("·", color=MUTED)
            dpg.add_text("review", color=COLOR)
            dpg.add_spacer(width=16)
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
            dpg.add_text("", tag=STATS_TAG, color=MUTED)

        status_parent = "bottom_bar" if dpg.does_item_exist("bottom_bar") else parent
        dpg.add_text("", tag=STATUS_TAG, parent=status_parent, color=MUTED)

        with dpg.file_dialog(
            tag=DIALOG_TAG,
            show=False,
            directory_selector=False,
            width=560,
            height=380,
            default_path=str(GRAPHS_DIR if GRAPHS_DIR.is_dir() else Path.cwd()),
            callback=self._on_dialog_pick,
        ):
            dpg.add_file_extension(GRAPH_SUFFIX)

        self.engine.on_graph_changed = self.refresh
        self.refresh()
        if not self._frame_registered:
            frame_pump.register(self._on_frame)
            self._frame_registered = True

    def shutdown(self) -> None:
        if self._frame_registered:
            frame_pump.unregister(self._on_frame)
            self._frame_registered = False

    def _on_frame(self) -> None:
        now = time.monotonic()
        if now - self._last_poll < _STATUS_POLL_S:
            return
        self._last_poll = now
        self._poll_live()

    def _poll_live(self) -> None:
        if not dpg.does_item_exist(LIVE_TAG):
            return
        try:
            if self._client is None:
                self._client = SupervisorClient()
            ok = self._client.redis_ok() and self._client.backend_ok()
        except Exception:
            ok = False
        self._live = ok
        dpg.configure_item(LIVE_TAG, label="  LIVE  " if ok else "  DOWN  ")

    def _on_live(self, sender=None, app_data=None, user_data=None) -> None:
        if self.engine.supervisor_enabled and not self.engine.supervisor_expanded:
            self.engine.toggle_supervisor()
        self._poll_live()

    # --- state ---

    def refresh(self) -> None:
        """Re-read the graphs directory and mirror which graph is open."""
        if not dpg.does_item_exist(SELECT_TAG):
            return
        self._by_label = {}
        for path in self.engine.graph_choices():
            label = path.stem if path.parent == GRAPHS_DIR else str(path)
            self._by_label[label] = path
        current = self.engine.graph_path()
        current_label = current.stem if current.parent == GRAPHS_DIR else str(current)
        dpg.configure_item(SELECT_TAG, items=sorted(self._by_label))
        dpg.set_value(SELECT_TAG, current_label)
        self.update_live_stats()

    def _status(self, text: str, color: tuple[int, int, int, int] = MUTED) -> None:
        if dpg.does_item_exist(STATUS_TAG):
            dpg.set_value(STATUS_TAG, text)
            dpg.configure_item(STATUS_TAG, color=color)

    def note(self, text: str, color: tuple[int, int, int, int] = MUTED) -> None:
        self._status(text, color)

    def _member_count(self) -> int:
        return len(self.engine.model.members)

    def update_live_stats(self) -> None:
        if not dpg.does_item_exist(STATS_TAG):
            return
        current = self.engine.graph_path()
        bus = getattr(self.engine, "cables", None)
        cables = len(bus.links) if bus is not None else 0
        zoom = getattr(self.engine, "zoom", 1.0)
        text = (
            f"  {self._member_count()} nodes    {cables} cables    "
            f"{zoom:.0%}    {current.stem}"
        )
        if dpg.get_value(STATS_TAG) == text:
            return
        dpg.set_value(STATS_TAG, text)

    # --- callbacks ---

    def _load(self, path: Path) -> None:
        try:
            self.engine.load_graph(path)
        except GraphError as exc:
            self._status(str(exc), STATUS_WARN)
            self.refresh()
            return
        except Exception as exc:  # noqa: BLE001 - a bad graph must not kill the UI
            log.exception("Loading graph %s failed", path)
            self._status(f"{path.name}: {exc}", STATUS_WARN)
            self.refresh()
            return
        cables = len(self.engine.model.connections)
        if cables:
            self._status(f"{self._member_count()} nodes, {cables} cables seated", SIGNAL)
        else:
            self._status(f"{self._member_count()} nodes seated", SIGNAL)

    def _on_select(self, sender=None, app_data=None, user_data=None) -> None:
        label = str(app_data or dpg.get_value(SELECT_TAG) or "")
        path = self._by_label.get(label)
        if path is None:
            return
        if path == self.engine.graph_path():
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
            self.engine.save_graph()
        except (GraphError, OSError) as exc:
            self._status(str(exc), STATUS_WARN)
            return
        cables = len(self.engine.model.connections)
        if cables:
            self._status(f"saved {self._member_count()} nodes, {cables} cables", SIGNAL)
        else:
            self._status(f"saved {self._member_count()} nodes", SIGNAL)

    def _on_save_as(self, sender=None, app_data=None, user_data=None) -> None:
        name = str(dpg.get_value(NAME_TAG) or "").strip()
        if not name:
            self._status("name a graph first", STATUS_WARN)
            return
        path = graph_path_for_name(name)
        try:
            self.engine.save_graph_as(path)
        except (GraphError, OSError) as exc:
            self._status(str(exc), STATUS_WARN)
            return
        dpg.set_value(NAME_TAG, "")
        self._status(f"saved {path.stem}", SIGNAL)

    def _on_capture(self, sender=None, app_data=None, user_data=None) -> None:
        try:
            captured = self.engine.capture_parameters()
        except (GraphError, OSError) as exc:
            self._status(str(exc), STATUS_WARN)
            return
        params = sum(len(values) for values in captured.values())
        cables = len(self.engine.model.connections)
        if not params and not cables:
            self._status("nothing to capture", MUTED)
            return
        parts = []
        if params:
            parts.append(f"{params} parameter(s)")
        if cables:
            parts.append(f"{cables} cable(s)")
        self._status(f"captured {', '.join(parts)}", SIGNAL)

    def _on_delete(self, sender=None, app_data=None, user_data=None) -> None:
        deleted = self.engine.graph_path()
        try:
            self.engine.delete_graph()
        except (GraphError, OSError) as exc:
            self._status(str(exc), STATUS_WARN)
            return
        self._status(f"deleted {deleted.stem}", SIGNAL)


def build_graph_bar(engine: DisplayEngine, parent: str) -> GraphBar:
    """Build the bar into ``parent`` and wire it to ``engine``."""
    bar = GraphBar(engine)
    bar.build(parent)
    engine.graph_bar = bar
    return bar
