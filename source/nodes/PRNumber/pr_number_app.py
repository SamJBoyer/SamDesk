"""Pull Number view — the last pull-request number and a lamp. Logic lives in ``pr_number_model``.

The view renders the model's state (``number``, ``arrivals``). A new delivery
flashes the lamp; the flash is view-only motion.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_ui import layout
from samdesk_ui.cables import add_json_pin
from samdesk_ui.hosted_model import ModelView
from samdesk_contracts.chrome import GATE, MUTED, STATUS_OK

from pr_number_model import PRNumberModel, pull_number  # noqa: F401 - re-exported for tests

DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = layout.ROW_H + 2 * layout.NODE_PADDING[1]
FLASH_SEC = 0.45

_LIVE: dict[str, "PRNumber"] = {}


class PRNumber(ModelView):
    model_class = PRNumberModel

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        super().__init__(parameters)
        self._flash = 0.0
        self._arrivals_seen: Optional[int] = None

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
        parameters: Optional[Mapping[str, str]] = None,
    ) -> None:
        _ = width, height, parameters
        self._root_tag = tag_prefix
        pin = add_json_pin(tag_prefix, role="in", node="PRNumber", caption="")
        for spacer in dpg.get_item_children(pin, 1) or ():
            dpg.configure_item(spacer, show=False)
        with self._layout, dpg.group(parent=pin, tag=self._tag("body")) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            layout.list_row(
                body,
                self._tag("row"),
                [
                    (
                        "input",
                        layout.FLEX,
                        self._tag("number"),
                        {
                            "readonly": True,
                            "hint": "number",
                            "tooltip": "Number of the last pull request.",
                        },
                    ),
                    (
                        "lamp",
                        layout.LAMP,
                        self._tag("lamp_dl"),
                        {
                            "dot": self._tag("lamp"),
                            "color": MUTED,
                            "tooltip": "Green when a pull request number is showing.",
                        },
                    ),
                ],
            )
        _LIVE[tag_prefix] = self
        dpg.set_item_user_data(parent, self.attach())

    # --- view ---------------------------------------------------------------

    def render(self, state: dict[str, Any]) -> None:
        arrivals = int(state.get("arrivals", 0))
        if self._arrivals_seen is not None and arrivals != self._arrivals_seen:
            self._flash = 1.0
        self._arrivals_seen = arrivals
        self._paint(str(state.get("number") or ""))

    def frame(self, dt: float) -> None:
        if self._flash <= 0.0:
            return
        self._flash = max(0.0, self._flash - dt / FLASH_SEC)
        self._paint(str(self.state().get("number") or ""))

    def _paint(self, number: str) -> None:
        field = self._tag("number")
        if dpg.does_item_exist(field):
            dpg.set_value(field, number)
        lamp = self._tag("lamp")
        if dpg.does_item_exist(lamp):
            if not number:
                color = MUTED
            elif self._flash > 0.12:
                color = GATE
            else:
                color = STATUS_OK
            dpg.configure_item(lamp, fill=color, color=color)

    def show_packet(self, packet: Mapping[str, Any]) -> None:
        """Paint one packet with no flash. Used by the layout preview."""
        self.hosted.poke(lambda model: model.on_value("json", dict(packet)))
        self._flash = 0.0
        self._paint(str(self.state().get("number") or ""))

    def shutdown(self) -> None:
        _LIVE.pop(self._root_tag, None)
        super().shutdown()


def build_ui(parent: str, **kwargs: object) -> None:
    PRNumber().build_ui(parent, **kwargs)  # type: ignore[arg-type]


def read_parameters(tag_prefix: str) -> dict[str, str]:
    _ = tag_prefix
    return {}


def preview_fixtures(state: str) -> dict | None:
    if state != "one":
        return None
    sample = {
        "event": "pull_request",
        "delivery": "preview",
        "body": {
            "action": "opened",
            "number": 358,
            "pull_request": {"number": 358, "title": "preview"},
        },
    }

    def feed(tag: str) -> None:
        node = _LIVE.get(tag)
        if node is not None:
            node.show_packet(sample)

    return {"feed": feed}
