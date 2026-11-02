"""Git Webhook — a JSON source. One pull-request packet on the JSON pin."""

from __future__ import annotations

from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import layout
from samdesk_contracts.cables import add_json_pin, current_graph, deliver_json, pin_tag
from samdesk_contracts.chrome import MUTED, STATUS_OK
from samdesk_contracts.json_cable import DeliveryWatch, delivery_log, face, face_line
from samdesk_contracts.parameters import coerce_parameters

DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = layout.ROW_H + 2 * layout.NODE_PADDING[1]

_LIVE: dict[str, "GitWebhook"] = {}


class GitWebhook:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        _ = coerce_parameters(parameters)
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._watch = DeliveryWatch()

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
        _ = parent, width, height, parameters
        self._root_tag = tag_prefix
        pin = add_json_pin(tag_prefix, role="out", node="git_webhook", caption="")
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
                        layout.W_XS,
                        self._tag("action"),
                        {
                            "readonly": True,
                            "hint": "waiting",
                            "tooltip": "Last pull request action.",
                        },
                    ),
                    (
                        "input",
                        layout.FLEX,
                        self._tag("title"),
                        {
                            "readonly": True,
                            "hint": "number and title",
                            "tooltip": "Pull request number and title.",
                        },
                    ),
                    (
                        "lamp",
                        layout.LAMP,
                        self._tag("lamp_dl"),
                        {
                            "dot": self._tag("lamp"),
                            "color": MUTED,
                            "tooltip": "Green when a delivery is on the pin. Grey before the first one.",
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
        _ = dt
        latest, fresh = self._poll()
        for pkt in fresh:
            deliver_json(self._root_tag, pkt)
        if latest is not None and not fresh:
            self._write(latest)
        self._paint(latest)

    def _poll(self) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        fresh = self._watch.take(delivery_log())
        return self._watch.latest, fresh

    def _write(self, pkt: Mapping[str, Any]) -> None:
        bus = current_graph()
        if bus is not None:
            bus.write(pin_tag(self._root_tag, "json", "out"), dict(pkt))

    def _paint(self, pkt: Mapping[str, Any] | None) -> None:
        fields = face(pkt)
        action = self._tag("action")
        title = self._tag("title")
        if dpg.does_item_exist(action):
            dpg.set_value(action, fields["action"])
        if dpg.does_item_exist(title):
            dpg.set_value(title, face_line(fields))
        lamp = self._tag("lamp")
        if dpg.does_item_exist(lamp):
            color = STATUS_OK if pkt is not None else MUTED
            dpg.configure_item(lamp, fill=color, color=color)

    def show_packet(self, pkt: Mapping[str, Any]) -> None:
        """Paint and hold one packet. Used by the layout preview."""
        self._watch.primed = True
        self._watch.latest = dict(pkt)
        self._write(pkt)
        self._paint(pkt)


def build_ui(parent: str, **kwargs: object) -> None:
    GitWebhook().build_ui(parent, **kwargs)  # type: ignore[arg-type]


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
            "number": 356,
            "pull_request": {"title": "JSON cable", "number": 356},
        },
    }

    def feed(tag: str) -> None:
        node = _LIVE.get(tag)
        if node is not None:
            node.show_packet(sample)

    return {"feed": feed}
