"""Git Webhook — the latest signed pull request.

The host ingress already checked the signature. This node reads
``metrics/ingress/pull-requests.jsonl`` and paints action, number, title,
and whether it merged. The packet itself stays on the node. It is not painted.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import layout
from samdesk_contracts.cables import current_graph
from samdesk_contracts.chrome import GATE, MUTED, PAPER, STATUS_OK, STATUS_PENDING
from samdesk_contracts.paths import pull_requests_path

DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = (
    3 * layout.ROW_H + 2 * layout.ITEM_SPACING[1] + 2 * layout.NODE_PADDING[1]
)

_WAITING = "waiting"
_DASH = "—"
_LIVE: dict[str, "GitWebhookNode"] = {}
_CLEAR = (0, 0, 0, 0)


def face_fields(packet: object) -> dict[str, str]:
    """The four words the face paints. No packet leaves the waiting marks."""
    blank = {
        "action": _WAITING,
        "number": _DASH,
        "title": _DASH,
        "merged": _DASH,
    }
    if not isinstance(packet, dict):
        return blank
    body = packet.get("body")
    if not isinstance(body, dict):
        return blank
    pull = body.get("pull_request")
    pull = pull if isinstance(pull, dict) else {}
    action = body.get("action")
    if isinstance(action, str) and action.strip():
        action_text = action.strip()
    else:
        action_text = _DASH
    number = body.get("number")
    if isinstance(number, bool) or not isinstance(number, int):
        number_text = _DASH
    else:
        number_text = f"#{number}"
    title = pull.get("title")
    if isinstance(title, str) and title.strip():
        title_text = title.strip()
    else:
        title_text = _DASH
    merged = pull.get("merged")
    if merged is True:
        merged_text = "yes"
    elif merged is False:
        merged_text = "no"
    else:
        merged_text = _DASH
    return {
        "action": action_text,
        "number": number_text,
        "title": title_text,
        "merged": merged_text,
    }


def lamp_color(packet: object) -> tuple[int, int, int, int]:
    """Green when this delivery merged, dim when it did not, blue while waiting."""
    if not isinstance(packet, dict):
        return STATUS_PENDING
    body = packet.get("body")
    pull = body.get("pull_request") if isinstance(body, dict) else None
    merged = pull.get("merged") if isinstance(pull, dict) else None
    if merged is True:
        return STATUS_OK
    return MUTED


def load_packets(path: Path) -> list[dict]:
    """Packets in ``path``, newest first. Broken lines and other events are skipped."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    found: list[dict] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict) or item.get("event") != "pull_request":
            continue
        if not isinstance(item.get("body"), dict):
            continue
        found.append(item)
    found.reverse()
    return found


def read_deliveries(tag_prefix: str) -> list[dict]:
    """READ_DELIVERIES. Packets newest first. Empty when this node is not hosted."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return []
    if not node._locked:
        node._refresh()
    return [copy.deepcopy(packet) for packet in node._packets]


class GitWebhookNode:
    def __init__(self) -> None:
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._packets: list[dict] = []
        self._stamp: object = object()
        self._seen = ""
        self._flash = 0.0
        self._lamp = STATUS_PENDING
        self._locked = False
        self._built = False
        self._flat = None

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
        self._flat = _flat_theme(PAPER)

        with self._layout, dpg.node_attribute(
            parent=parent, attribute_type=dpg.mvNode_Attr_Static
        ) as attr:
            with dpg.group(parent=attr, tag=self._tag("body")) as body:
                dpg.bind_item_theme(body, layout.node_body_theme())
                layout.list_row(
                    body,
                    self._tag("action_row"),
                    [
                        (
                            "button",
                            layout.FLEX,
                            self._tag("action"),
                            {"label": _WAITING, "tooltip": "action"},
                        ),
                        (
                            "lamp",
                            layout.LAMP,
                            self._tag("lamp"),
                            {
                                "dot": self._tag("lamp_dot"),
                                "color": STATUS_PENDING,
                                "tooltip": "merged",
                            },
                        ),
                    ],
                )
                layout.button(
                    body,
                    self._tag("title"),
                    _DASH,
                    layout.W_XL,
                    tooltip="title",
                )
                layout.list_row(
                    body,
                    self._tag("meta_row"),
                    [
                        (
                            "button",
                            layout.W_S,
                            self._tag("number"),
                            {"label": _DASH, "tooltip": "number"},
                        ),
                        (
                            "button",
                            layout.FLEX,
                            self._tag("merged"),
                            {"label": _DASH, "tooltip": "merged"},
                        ),
                    ],
                )
        for suffix in ("action", "title", "number", "merged"):
            tag = self._tag(suffix)
            if self._flat is not None and _item_exists(tag):
                dpg.bind_item_theme(tag, self._flat)

        dpg.set_item_user_data(parent, self.attach())
        self._built = True
        _LIVE[tag_prefix] = self
        self._refresh()

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def _apply_zoom(self, zoom: float) -> None:
        self._layout.apply_zoom(zoom)
        self._show(self._packets[0] if self._packets else None)

    def attach(self):
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            bus.attach(
                key,
                evaluate=self.evaluate,
                apply_zoom=self._apply_zoom,
                zoomable=self.zoomable_items(),
            )

        def close() -> None:
            self.shutdown()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def evaluate(self, dt: float) -> None:
        self._flash = max(0.0, self._flash - dt / 0.16)
        self._refresh()
        self._paint()

    def _refresh(self) -> None:
        if self._locked:
            return
        path = pull_requests_path()
        try:
            stat = path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            stamp = None
        if stamp == self._stamp:
            return
        self._stamp = stamp
        packets = load_packets(path) if stamp is not None else []
        newest = str(packets[0].get("delivery") or "") if packets else ""
        if newest and newest != self._seen:
            self._flash = 1.0
        self._seen = newest
        self._packets = packets
        self._show(packets[0] if packets else None)

    def _show(self, packet: dict | None) -> None:
        fields = face_fields(packet)
        self._lamp = lamp_color(packet)
        if not self._built:
            return
        self._set_label("action", fields["action"])
        title = fields["title"]
        self._set_label("title", title, tip=title if title != _DASH else "title")
        self._set_label("number", fields["number"])
        self._set_label("merged", fields["merged"])
        self._paint()

    def _set_label(self, suffix: str, text: str, *, tip: str | None = None) -> None:
        tag = self._tag(suffix)
        if not _item_exists(tag):
            return
        label = _fit_label(text, tag)
        try:
            current = str(dpg.get_item_configuration(tag).get("label") or "")
        except Exception:
            current = ""
        if current != label:
            dpg.configure_item(tag, label=label)
        if tip is not None:
            _set_tip(tag, tip)

    def _paint(self) -> None:
        if not self._built:
            return
        color = GATE if self._flash > 0.12 else self._lamp
        tag = self._tag("lamp_dot")
        if _item_exists(tag):
            dpg.configure_item(tag, fill=color, color=color)

    def shutdown(self) -> None:
        _LIVE.pop(self._root_tag, None)


def _item_exists(tag: str) -> bool:
    try:
        return bool(dpg.does_item_exist(tag))
    except Exception:
        return False


def _flat_theme(text):
    """Label row. Same slot as a button, with no face and no hover plate."""
    with dpg.theme() as theme:
        with dpg.theme_component(dpg.mvButton):
            dpg.add_theme_color(dpg.mvThemeCol_Button, _CLEAR)
            dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, _CLEAR)
            dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, _CLEAR)
            dpg.add_theme_color(dpg.mvThemeCol_Text, text)
            dpg.add_theme_color(dpg.mvThemeCol_Border, _CLEAR)
            dpg.add_theme_style(dpg.mvStyleVar_FrameBorderSize, 0)
    return theme


def _node_font():
    bus = current_graph()
    zoom = 1.0
    if bus is not None:
        try:
            zoom = float(bus.zoom or 1.0)
        except (TypeError, ValueError):
            zoom = 1.0
    try:
        from engine.fonts import node_font_tag
    except Exception:
        return None
    try:
        return node_font_tag(zoom)
    except Exception:
        return None


def _text_px(text: str) -> float:
    font = _node_font()
    try:
        size = dpg.get_text_size(text, font=font) if font else dpg.get_text_size(text)
    except Exception:
        return 0.0
    if not size:
        return 0.0
    return float(size[0])


def _fit_label(text: str, tag: str) -> str:
    """Keep the label inside the button. The tooltip holds the rest."""
    if not text:
        return _DASH
    zoom = 1.0
    bus = current_graph()
    if bus is not None:
        try:
            zoom = float(bus.zoom or 1.0)
        except (TypeError, ValueError):
            zoom = 1.0
    try:
        width = int(dpg.get_item_configuration(tag).get("width") or 0)
    except Exception:
        width = 0
    if width <= 0:
        width = layout.W_XL
    limit = max(8, width - 2 * layout.FRAME_PADDING[0] * zoom - 1)
    if _text_px(text) <= limit or _text_px(text) <= 0:
        return text
    ellipsis = "…"
    lo, hi = 0, len(text)
    best = ellipsis
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = text[:mid].rstrip() + ellipsis
        if _text_px(candidate) <= limit:
            best = candidate
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _set_tip(tag: str, text: str) -> None:
    tip = f"{tag}::tip"
    if not _item_exists(tip):
        return
    try:
        children = dpg.get_item_children(tip, 1) or []
    except Exception:
        return
    if not children:
        return
    try:
        if dpg.get_value(children[0]) != text:
            dpg.set_value(children[0], text)
    except Exception:
        return


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    _ = parameters
    GitWebhookNode().build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


def read_parameters(tag_prefix: str) -> dict[str, str]:
    _ = tag_prefix
    return {}


def _sample(action: str, number: int, title: str, merged: bool, delivery: str) -> dict:
    return {
        "event": "pull_request",
        "delivery": delivery,
        "body": {
            "action": action,
            "number": number,
            "pull_request": {"title": title, "merged": merged},
            "repository": {"full_name": "acme/widgets"},
            "sender": {"login": "ada"},
        },
    }


def _hold(tag_prefix: str, packet: dict | None) -> None:
    node = _LIVE.get(tag_prefix)
    if node is None:
        return
    node._locked = True
    node._packets = [] if packet is None else [packet]
    node._seen = "" if packet is None else str(packet.get("delivery") or "")
    node._flash = 0.0
    node._show(packet)


_PREVIEWS = {
    "one": _sample("opened", 12, "Show the webhook", False, "one"),
    "many": _sample("closed", 12, "Show the webhook", True, "many"),
    "long": _sample(
        "synchronize",
        131,
        "Rework the supervisor so every node restarts after a canvas reload",
        False,
        "long",
    ),
}


def preview_fixtures(state: str) -> Optional[dict]:
    """Fake data for ``scripts/node_preview.py``. ``None``: state does not apply."""
    if state == "empty":
        return {"feed": lambda tag: _hold(tag, None)}
    packet = _PREVIEWS.get(state)
    if packet is None:
        return None
    return {"feed": lambda tag, packet=packet: _hold(tag, packet)}
