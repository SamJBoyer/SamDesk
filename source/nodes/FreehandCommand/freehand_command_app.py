"""Freehand Command — a COMMAND output.

The box is the prompt. The COMMAND pin holds that text as it is typed.
Enter adds a line. PROMPT saves the box text.
"""

from __future__ import annotations

from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_ui import layout
from samdesk_ui.cables import broadcast_command, add_command_pin, current_graph
from samdesk_contracts.parameters import coerce_parameters

PARAM_PROMPT = "PROMPT"

TEXT_W = layout.W_XL
TEXT_ROWS = 10
TEXT_H = layout.well_height(TEXT_ROWS)
DEFAULT_WIDTH = TEXT_W + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = TEXT_H + 2 * layout.NODE_PADDING[1]

_LIVE: dict[str, "FreehandCommand"] = {}


class FreehandCommand:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        values = coerce_parameters(parameters)
        self._text = values.get(PARAM_PROMPT, "")
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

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

        pin = add_command_pin(
            tag_prefix, role="out", node="FreehandCommand", caption=""
        )
        for spacer in dpg.get_item_children(pin, 1) or ():
            dpg.configure_item(spacer, show=False)

        with self._layout:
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
                    default_value=self._text,
                    hint="prompt",
                    callback=self._on_edit,
                    on_enter=False,
                )
                self._layout.record(self._tag("prompt"), TEXT_W, TEXT_H)
                layout.tooltip(self._tag("prompt"), "prompt · enter adds a line")

        dpg.set_item_user_data(parent, self.attach())
        _LIVE[tag_prefix] = self
        self._broadcast()

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def attach(self):
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            bus.attach(
                key,
                evaluate=self.evaluate,
                apply_zoom=self._layout.apply_zoom,
                zoomable=self.zoomable_items(),
            )

        def close() -> None:
            self.shutdown()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def evaluate(self, dt: float) -> None:
        _ = dt
        self._broadcast()

    def insert_prompt(self, prompt: str) -> None:
        """Replace the box. The COMMAND pin holds that text."""
        self._text = "" if prompt is None else str(prompt)
        tag = self._tag("prompt")
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, self._text)
        self._broadcast()

    def _on_edit(self, sender=None, app_data=None, user_data=None) -> None:
        """A keystroke. The pin holds the box."""
        _ = sender, app_data, user_data
        self._broadcast()

    def _field(self) -> str:
        tag = self._tag("prompt")
        if not dpg.does_item_exist(tag):
            return self._text
        value = dpg.get_value(tag)
        return "" if value is None else str(value)

    def _broadcast(self) -> None:
        self._text = self._field()
        broadcast_command(self._root_tag, self._text)

    def shutdown(self) -> None:
        _LIVE.pop(self._root_tag, None)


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
    """The box text. That text is the COMMAND."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return {}
    return {PARAM_PROMPT: node._field()}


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
