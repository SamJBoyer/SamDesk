"""Git Webhook view — the last pull request's action, number and title. Logic lives in ``webhook_model``.

The view renders the model's state (``action``, ``line``, ``lit``). It has no
input: the model follows the delivery log by itself.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_ui import layout
from samdesk_ui.cables import add_json_pin
from samdesk_ui.hosted_model import ModelView
from samdesk_contracts.chrome import MUTED, STATUS_OK

from webhook_model import POLL_SEC, WebhookModel  # noqa: F401

DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = layout.ROW_H + 2 * layout.NODE_PADDING[1]

_LIVE: dict[str, "Webhook"] = {}


class Webhook(ModelView):
    model_class = WebhookModel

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
        pin = add_json_pin(tag_prefix, role="out", node="Webhook", caption="")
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
        _LIVE[tag_prefix] = self
        dpg.set_item_user_data(parent, self.attach())

    # --- view ---------------------------------------------------------------

    def render(self, state: dict[str, Any]) -> None:
        action = self._tag("action")
        title = self._tag("title")
        if dpg.does_item_exist(action):
            dpg.set_value(action, str(state.get("action") or ""))
        if dpg.does_item_exist(title):
            dpg.set_value(title, str(state.get("line") or ""))
        lamp = self._tag("lamp")
        if dpg.does_item_exist(lamp):
            color = STATUS_OK if state.get("lit") else MUTED
            dpg.configure_item(lamp, fill=color, color=color)

    def show_packet(self, pkt: Mapping[str, Any]) -> None:
        """Show one packet as the latest. Used by the layout preview."""

        def hold(model: WebhookModel) -> None:
            model._primed = True
            model._latest = dict(pkt)
            model.changed()

        self.hosted.poke(hold)

    def shutdown(self) -> None:
        _LIVE.pop(self._root_tag, None)
        super().shutdown()


def build_ui(parent: str, **kwargs: object) -> None:
    Webhook().build_ui(parent, **kwargs)  # type: ignore[arg-type]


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
