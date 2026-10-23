"""Git Webhook — a JSON source for a signed pull_request delivery.

The host ingress already checked the signature. This node reads the packet
the ingress wrote, shows action, number, title, and whether it merged, and
publishes the whole packet on its JSON source. It does not open a socket,
does not hold the webhook secret, and does not emit a pulse.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import layout
from samdesk_contracts.cables import add_json_pin, emit_json
from samdesk_contracts.chrome import GREEN, MUTED
from samdesk_contracts.dpg_live import dpg_live
from samdesk_contracts.ingress_mail import log_path, packet_key, read_packets

STATUS_W = layout.fit_width(layout.LAMP, total=layout.W_XL)
TITLE_W = layout.W_XL
DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = (
    2 * layout.ROW_H + layout.ITEM_SPACING[1] + 2 * layout.NODE_PADDING[1]
)

_LIVE: dict[str, "GitWebhookNode"] = {}


def _body(packet: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(packet, Mapping):
        return {}
    body = packet.get("body")
    return body if isinstance(body, dict) else {}


def _pull(packet: Mapping[str, Any] | None) -> dict[str, Any]:
    pull = _body(packet).get("pull_request")
    return pull if isinstance(pull, dict) else {}


def status_text(packet: Mapping[str, Any] | None) -> str:
    """Action and number for the face. A missing number is left off."""
    body = _body(packet)
    parts: list[str] = []
    action = body.get("action")
    if isinstance(action, str) and action.strip():
        parts.append(action.strip())
    number = body.get("number")
    if isinstance(number, int) and not isinstance(number, bool):
        parts.append(f"#{number}")
    return "  ".join(parts)


def title_text(packet: Mapping[str, Any] | None) -> str:
    """Pull request title. Anything else stays blank."""
    title = _pull(packet).get("title")
    return title if isinstance(title, str) else ""


def merged_flag(packet: Mapping[str, Any] | None) -> bool | None:
    """``pull_request.merged`` when it is a boolean. A sha is not a merge."""
    merged = _pull(packet).get("merged")
    if isinstance(merged, bool):
        return merged
    return None


def fit_line(text: str, width: int) -> str:
    """Shorten ``text`` so it fits ``width`` pixels. The packet is unchanged."""
    shown = " ".join(str(text or "").split())
    if not shown or width <= 0:
        return ""
    try:
        size = dpg.get_text_size(shown)
    except Exception:
        size = None
    if size is None:
        if len(shown) <= 42:
            return shown
        return shown[:41].rstrip() + "…"
    if size[0] <= width:
        return shown
    lo, hi = 0, len(shown)
    best = "…"
    while lo <= hi:
        mid = (lo + hi) // 2
        candidate = shown[:mid].rstrip() + "…"
        try:
            got = dpg.get_text_size(candidate)
        except Exception:
            got = None
        if got is not None and got[0] <= width:
            best = candidate
            lo = mid + 1
        else:
            hi = mid - 1
    return best


class GitWebhookNode:
    def __init__(self) -> None:
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._packets: list[dict[str, Any]] = []
        self._seen: set[str] = set()
        self._primed = False
        self._stamp: tuple[int, int] | None = None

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
        _ = parent, width, height
        pin = add_json_pin(tag_prefix, role="out", node="git_webhook", caption="")
        for spacer in dpg.get_item_children(pin, 1) or ():
            dpg.configure_item(spacer, show=False)
        with self._layout, dpg.group(parent=pin, tag=self._tag("body")) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            layout.list_row(
                body,
                self._tag("status_row"),
                [
                    (
                        "input",
                        layout.FLEX,
                        self._tag("action"),
                        {
                            "readonly": True,
                            "hint": "action",
                            "tooltip": "action and number from the latest delivery",
                        },
                    ),
                    (
                        "lamp",
                        layout.LAMP,
                        self._tag("merged_lamp"),
                        {
                            "dot": self._tag("merged"),
                            "color": MUTED,
                            "tooltip": "green when the pull request merged",
                        },
                    ),
                ],
                total=layout.W_XL,
            )
            layout.list_row(
                body,
                self._tag("title_row"),
                [
                    (
                        "input",
                        TITLE_W,
                        self._tag("title"),
                        {
                            "readonly": True,
                            "hint": "title",
                            "tooltip": "pull request title",
                        },
                    ),
                ],
                total=TITLE_W,
            )
        dpg.set_item_user_data(parent, self.attach())
        _LIVE[tag_prefix] = self
        self.poll()

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def attach(self):
        from samdesk_contracts.cables import current_graph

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
            from samdesk_contracts.cables import current_graph as live_graph

            live = live_graph()
            if live is not None:
                live.detach(key)

        return close

    def evaluate(self, dt: float) -> None:
        _ = dt
        self.poll()

    def absorb(self, packets: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Remember ``packets`` (newest first). Return new ones, oldest first.

        The first call learns what is already in the mailbox and publishes
        nothing. A later call returns only packets this node has not seen.
        """
        self._packets = list(packets)
        fresh: list[dict[str, Any]] = []
        for packet in reversed(packets):
            key = packet_key(packet)
            if key in self._seen:
                continue
            self._seen.add(key)
            fresh.append(packet)
        publish = self._primed
        self._primed = True
        return fresh if publish else []

    def poll(self) -> None:
        """Read the ingress mailbox. A new packet is published on the JSON source."""
        path = log_path()
        try:
            stat = path.stat()
        except OSError:
            self._primed = True
            return
        stamp = (getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1e9)), stat.st_size)
        if stamp == self._stamp:
            return
        try:
            packets = read_packets(path)
        except OSError:
            return
        self._stamp = stamp
        fresh = self.absorb(packets)
        for packet in fresh:
            emit_json(self._root_tag, packet)
        self._paint(packets[0] if packets else None)

    def _paint(self, packet: Mapping[str, Any] | None) -> None:
        if not dpg_live():
            return
        action = self._tag("action")
        if not dpg.does_item_exist(action):
            return
        inner = max(0, STATUS_W - 2 * layout.FRAME_PADDING[0] - 4)
        title_inner = max(0, TITLE_W - 2 * layout.FRAME_PADDING[0] - 4)
        dpg.set_value(action, fit_line(status_text(packet), inner))
        title = self._tag("title")
        if dpg.does_item_exist(title):
            dpg.set_value(title, fit_line(title_text(packet), title_inner))
        merged = merged_flag(packet)
        color = GREEN if merged else MUTED
        dot = self._tag("merged")
        if dpg.does_item_exist(dot):
            dpg.configure_item(dot, fill=color, color=color)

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
    _ = parameters
    GitWebhookNode().build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


def read_deliveries(tag_prefix: str) -> list[dict[str, Any]]:
    """Whole packets this node holds, newest first."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return []
    return list(node._packets)


def preview_fixtures(state: str) -> Optional[dict]:
    """Fake data for ``scripts/node_preview.py``. ``None``: state does not apply."""
    if state == "empty":
        return {}
    samples = {
        "one": {
            "event": "pull_request",
            "delivery": "preview-one",
            "body": {
                "action": "closed",
                "number": 343,
                "pull_request": {
                    "title": "Show deliveries",
                    "merged": True,
                    "merge_commit_sha": "abc123",
                },
            },
        },
        "long": {
            "event": "pull_request",
            "delivery": "preview-long",
            "body": {
                "action": "synchronize",
                "number": 12,
                "pull_request": {
                    "title": (
                        "An unusually long pull request title that must stay "
                        "inside the node instead of running past the padding"
                    ),
                    "merged": False,
                    "merge_commit_sha": "still-set",
                },
            },
        },
    }
    packet = samples.get(state)
    if packet is None:
        return None

    def feed(tag_prefix: str) -> None:
        node = _LIVE.get(tag_prefix)
        if node is None:
            return
        node._packets = [packet]
        node._paint(packet)

    return {"feed": feed}
