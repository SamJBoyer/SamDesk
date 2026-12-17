"""Bottom panel: the status line and the keymap whisper.

Any panel or FE sets the status line by publishing ``ENGINE:STATUS``.
"""

from __future__ import annotations

import dearpygui.dearpygui as dpg
from samdesk_contracts.chrome import HINT, MUTED, STATUS_OK, STATUS_WARNING
from samdesk_ui.panel import BOTTOM, Panel
from samdesk_contracts.pubsub import STATUS, TONE_NOTE, TONE_OK, TONE_WARN, Fields

from samdesk_canvas.hotkeys import SAVE_WHISPER

STATUS_BAR_TAG = "bottom_bar"
STATUS_TAG = f"{STATUS_BAR_TAG}::status"
KEYMAP_TAG = f"{STATUS_BAR_TAG}::keymap"
KEYMAP = (
    "del selected  ·  wheel zoom  ·  arrows pan  ·  middle-drag pan  ·  "
    f"{SAVE_WHISPER}  ·  drag catalog onto the graph"
)
TONE_COLORS = {TONE_NOTE: MUTED, TONE_OK: STATUS_OK, TONE_WARN: STATUS_WARNING}


class StatusPanel(Panel):
    panel_id = "status"
    slot = BOTTOM
    tag = STATUS_BAR_TAG

    def build(self, parent: str) -> None:
        dpg.add_spacer(width=1, parent=parent)
        dpg.add_text("", tag=STATUS_TAG, parent=parent, color=MUTED)
        dpg.add_spacer(width=24, parent=parent)
        dpg.add_text(KEYMAP, tag=KEYMAP_TAG, parent=parent, color=HINT)
        self.subscribe(STATUS, self._on_status)

    def show(self, text: str, tone: str = TONE_NOTE) -> None:
        if not dpg.does_item_exist(STATUS_TAG):
            return
        dpg.set_value(STATUS_TAG, text)
        dpg.configure_item(STATUS_TAG, color=TONE_COLORS.get(tone, MUTED))

    def _on_status(self, fields: Fields) -> None:
        self.show(str(fields.get("text") or ""), str(fields.get("tone") or TONE_NOTE))
