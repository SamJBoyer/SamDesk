"""Freehand Command view — the prompt box and its lamp. Logic lives in ``freehand_command_model``.

The box is a prompt. Typing stays in the view. Ctrl+Enter sends the box's
text as ``INSERT_PROMPT``; Enter adds a line. The view draws the model's
committed text into the box after each commit, and the lamp says whether the
box still matches what the pin carries.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_ui import layout
from samdesk_ui.cables import add_command_pin
from samdesk_ui.hosted_model import ModelView
from samdesk_contracts.chrome import MUTED, STATUS_OFF, STATUS_OK, STATUS_WARN

from freehand_command_model import PARAM_PROMPT, FreehandCommandModel  # noqa: F401

TEXT_W = layout.W_XL
TEXT_ROWS = 10
TEXT_H = layout.well_height(TEXT_ROWS)
DEFAULT_WIDTH = TEXT_W + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = (
    layout.ROW_H + layout.ITEM_SPACING[1] + TEXT_H + 2 * layout.NODE_PADDING[1]
)

WORD_COMMITTED = "committed"
WORD_EDITED = "edited"

_LIVE: dict[str, "FreehandCommand"] = {}


def _ctrl_down() -> bool:
    for name in ("mvKey_LControl", "mvKey_RControl"):
        key = getattr(dpg, name, None)
        if key is None:
            continue
        try:
            if dpg.is_key_down(key):
                return True
        except Exception:
            continue
    return False


def _field_hot(tag: str) -> bool:
    """True while the prompt box has the key."""
    if not dpg.does_item_exist(tag):
        return False
    try:
        if dpg.is_item_focused(tag) or dpg.is_item_active(tag):
            return True
    except Exception:
        pass
    try:
        focused = dpg.get_focused_item()
    except Exception:
        return False
    if focused in (None, 0, ""):
        return False
    if focused == tag:
        return True
    try:
        return int(focused) == int(dpg.get_alias_id(tag))
    except (TypeError, ValueError):
        return False


class FreehandCommand(ModelView):
    model_class = FreehandCommandModel

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        super().__init__(parameters)
        self._commits_drawn: Optional[int] = None

    @property
    def _committed(self) -> str:
        return str(self.state()["committed"])

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        self._root_tag = tag_prefix
        _ = width, height
        committed = self._committed

        # The pin attribute is the status row, so the COMMAND pin sits at the
        # top of the body. The prompt fills the attribute under it.
        pin = add_command_pin(
            tag_prefix, role="out", node="FreehandCommand", caption=""
        )
        for spacer in dpg.get_item_children(pin, 1) or ():
            dpg.configure_item(spacer, show=False)

        with self._layout:
            head = dpg.add_group(parent=pin, tag=self._tag("head"))
            dpg.bind_item_theme(head, layout.node_body_theme())
            with layout.row(head, self._tag("mark_row")):
                layout.lamp(
                    self._tag("mark_row"),
                    self._tag("lamp_dl"),
                    self._tag("lamp"),
                    self._lamp_color(committed, True),
                    tooltip=self._mark_tip(True),
                )
                # The word used to sit beside the lamp. The value stays.
                layout.status_line(
                    self._tag("mark_row"),
                    self._tag("mark"),
                    WORD_COMMITTED,
                    color=MUTED,
                    show=False,
                )
            with dpg.node_attribute(
                parent=parent, attribute_type=dpg.mvNode_Attr_Static
            ) as body:
                dpg.bind_item_theme(body, layout.node_body_theme())
                dpg.add_input_text(
                    parent=body,
                    tag=self._tag("prompt"),
                    multiline=True,
                    width=TEXT_W,
                    height=TEXT_H,
                    default_value=committed,
                    hint="prompt",
                    callback=self._on_edit,
                    on_enter=False,
                )
                self._layout.record(self._tag("prompt"), TEXT_W, TEXT_H)
                layout.tooltip(
                    self._tag("prompt"),
                    "prompt · enter adds a line · ctrl+enter sends the command",
                )

        with dpg.handler_registry(tag=self._tag("keys")):
            dpg.add_key_press_handler(
                key=dpg.mvKey_Return,
                tag=self._tag("commit_key"),
                callback=self._on_commit_key,
            )
            keypad = getattr(dpg, "mvKey_KeypadEnter", None)
            if keypad is not None:
                dpg.add_key_press_handler(
                    key=keypad,
                    tag=self._tag("commit_keypad"),
                    callback=self._on_commit_key,
                )

        _LIVE[tag_prefix] = self
        dpg.set_item_user_data(parent, self.attach())

    # --- view ---------------------------------------------------------------

    def render(self, state: dict[str, Any]) -> None:
        commits = int(state.get("commits", 0))
        if commits != self._commits_drawn:
            self._commits_drawn = commits
            tag = self._tag("prompt")
            if dpg.does_item_exist(tag):
                dpg.set_value(tag, str(state.get("committed", "")))
        self._paint()

    def frame(self, dt: float) -> None:
        _ = dt
        self._paint()

    def insert_prompt(self, prompt: str) -> None:
        """INSERT_PROMPT on the hosted model: the box shows it and the pin carries it."""
        self.request("INSERT_PROMPT", prompt="" if prompt is None else str(prompt))

    def _on_edit(self, sender=None, app_data=None, user_data=None) -> None:
        """A keystroke. The lamp moves. The pin does not."""
        _ = sender, app_data, user_data
        self._paint()

    def _on_commit_key(self, sender=None, app_data=None, user_data=None) -> None:
        """Enter inserts a line. Ctrl+Enter commits, and only while the box is hot."""
        _ = sender, app_data, user_data
        if not _ctrl_down() or not _field_hot(self._tag("prompt")):
            return
        self._commit_field()

    def _commit_field(self) -> None:
        self.insert_prompt(self._field())

    def _field(self) -> str:
        tag = self._tag("prompt")
        if not dpg.does_item_exist(tag):
            return self._committed
        value = dpg.get_value(tag)
        return "" if value is None else str(value)

    def _lamp_color(self, committed: str, synced: bool):
        if not synced:
            return STATUS_WARN
        if committed.strip():
            return STATUS_OK
        return STATUS_OFF

    def _mark_tip(self, synced: bool) -> str:
        if synced:
            return "committed · the pin has this text"
        return "edited · ctrl+enter sends it"

    def _paint(self) -> None:
        committed = self._committed
        synced = self._field() == committed
        mark = self._tag("mark")
        if dpg.does_item_exist(mark):
            dpg.set_value(mark, WORD_COMMITTED if synced else WORD_EDITED)
        dot = self._tag("lamp")
        if dpg.does_item_exist(dot):
            color = self._lamp_color(committed, synced)
            dpg.configure_item(dot, fill=color, color=color)
            dpg.set_item_user_data(dot, color)
        hover = f"{self._tag('lamp_dl')}::hover"
        if dpg.does_item_exist(hover):
            layout.set_tooltip(hover, self._mark_tip(synced))

    def shutdown(self) -> None:
        registry = self._tag("keys")
        if dpg.does_item_exist(registry):
            dpg.delete_item(registry)
        _LIVE.pop(self._root_tag, None)
        super().shutdown()


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    FreehandCommand(parameters).build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


def insert_prompt(tag_prefix: str, prompt: str) -> bool:
    """INSERT_PROMPT. False when that tag is not hosted."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return False
    node.insert_prompt(prompt)
    return True


def read_parameters(tag_prefix: str) -> dict[str, str]:
    """The committed prompt. An uncommitted edit stays off the graph."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return {}
    return node.hosted.parameters()


def preview_fixtures(state: str) -> Optional[dict]:
    """Fake data for ``scripts/node_preview.py``. ``None``: state does not apply."""
    if state == "empty":
        return {}
    prompts = {
        "one": "fix the gate",
        "many": "fix the gate\nkeep the tests\nleave the branch",
        "long": (
            "Rewrite the cable seating so a saved link\n"
            "opens on the matching pin, and keep the\n"
            "status line to one short sentence."
        ),
    }
    prompt = prompts.get(state)
    if prompt is None:
        return None
    return {"parameters": {PARAM_PROMPT: prompt}}
