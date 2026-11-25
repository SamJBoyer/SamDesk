"""Pull Number — a JSON input. The face is the last pull-request number."""

from __future__ import annotations

from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_ui import layout
from samdesk_ui.cables import add_json_pin, connected_json, current_graph
from samdesk_contracts.chrome import GATE, MUTED, STATUS_OK
from samdesk_contracts.json_cable import json_at
from samdesk_contracts.parameters import coerce_parameters

DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = layout.ROW_H + 2 * layout.NODE_PADDING[1]

_LIVE: dict[str, "PRNumber"] = {}


def pull_number(packet: Mapping[str, Any] | None) -> str:
    """Pull-request number on a packet, or ``""`` when that field is absent.

    A flat cable dict carries ``number``. A nested packet uses ``body.number``,
    then ``body.pull_request.number``.
    """
    if isinstance(packet, Mapping) and "body" not in packet:
        flat = str(packet.get("number") or "").strip()
        return flat if flat.isdigit() else ""
    number = json_at(packet, "body.number")
    if number is None:
        number = json_at(packet, "body.pull_request.number")
    if isinstance(number, bool) or number is None:
        return ""
    if isinstance(number, int):
        return str(number)
    if isinstance(number, float) and number.is_integer():
        return str(int(number))
    text = str(number).strip()
    return text if text.isdigit() else ""


class PRNumber:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        _ = coerce_parameters(parameters)
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._number = ""
        self._delivery = ""
        self._flash = 0.0

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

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
        pin = add_json_pin(
            tag_prefix,
            role="in",
            node="PRNumber",
            caption="",
        )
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
        dpg.set_item_user_data(parent, self.attach())
        _LIVE[tag_prefix] = self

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
            _LIVE.pop(self._root_tag, None)
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def evaluate(self, dt: float) -> None:
        seated = connected_json(self._root_tag)
        if isinstance(seated, dict):
            delivery = str(seated.get("delivery") or "").strip()
            number = pull_number(seated)
            if delivery and delivery != self._delivery:
                self._delivery = delivery
                self._flash = 1.0
            if number:
                self._number = number
        if self._flash > 0.0:
            self._flash = max(0.0, self._flash - dt / 0.45)
        self._paint()

    def _on_packet(self, packet: Mapping[str, Any]) -> None:
        if str(packet.get("event") or "") != "pull_request":
            return
        delivery = str(packet.get("delivery") or "").strip()
        if not delivery:
            return
        number = pull_number(packet)
        if delivery != self._delivery:
            self._delivery = delivery
            self._flash = 1.0
        self._number = number
        self._paint()

    def _paint(self) -> None:
        field = self._tag("number")
        if dpg.does_item_exist(field):
            dpg.set_value(field, self._number)
        lamp = self._tag("lamp")
        if dpg.does_item_exist(lamp):
            if not self._number:
                color = MUTED
            elif self._flash > 0.12:
                color = GATE
            else:
                color = STATUS_OK
            dpg.configure_item(lamp, fill=color, color=color)

    def show_packet(self, packet: Mapping[str, Any]) -> None:
        """Paint one packet. Used by the layout preview."""
        self._on_packet(packet)
        self._flash = 0.0
        self._paint()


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
