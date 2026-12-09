"""Merge Resolver view: the base row, the lamp, the depth field, and the well of conflicting pulls.

Logic lives in ``merge_resolver_model``: the conflicting pulls, the fixes in
hand (claims), the TARGET base, the status, and the press (a WORK hash on the
pull's own branch). The view renders the model's state and forwards input: a
row press sends ``SEND_TICKET``, the depth field ``set_max_depth``. The
pulsing of the lamp while a poll runs is view-only motion.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts.chrome import STATUS_FAIL
from samdesk_contracts.human_gate import (  # noqa: F401 - the model's GitHub reads resolve here first
    MERGE_CHECK_FAILURE,
    check_repo,
    list_merge_prs,
    normalize_repo_url,
    parse_github_repo,
)
from samdesk_contracts.supervisor_client import redis_connect  # noqa: F401 - an io name
from samdesk_contracts.wire.claims import (  # noqa: F401 - re-exported for older callers
    CLAIMED,
    FAILED,
    SessionOrders,
    issue_claims,
)
from samdesk_ui import layout
from samdesk_ui.board import PollBoard, clamp_depth, row_theme
from samdesk_ui.cables import (  # noqa: F401 - dispatch resolves here (tests patch it)
    add_repo_pin,
    add_target_pin,
    add_when_pin,
    add_work_order_pin,
    dispatch_to_connected_inputs,
)

from merge_resolver_model import (  # noqa: F401 - re-exported for older callers and tests
    COLOR_CONFLICT,
    COLOR_DIM,
    COLOR_FAULT,
    COLOR_FIXING,
    COLOR_LIVE,
    FIX_INSTRUCTIONS,
    PARAM_MAX_DEPTH,
    GateRow,
    MergeResolverModel,
    _branch_base,
)

ROW_H = layout.ROW_H
DEFAULT_DEPTH = 2
MAX_DEPTH_LIMIT = 20
DEPTH_W = layout.fit_width(layout.W_XS)
DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = 4 * ROW_H + layout.well_height(DEFAULT_DEPTH) + 5 * layout.ITEM_SPACING[1]


# Keep live instances alive while their embed windows exist.
_LIVE: dict[str, "MergeResolver"] = {}


class MergeResolver(PollBoard):
    NODE = "MergeResolver"
    WELL = "issue_scroll"
    ROW_GROUP = "issue_row_{}"
    ROW_BUTTON = "issue_btn_{}"
    live = _LIVE
    model_class = MergeResolverModel
    MODEL_FIELDS = (
        "_rows",
        "_stale",
        "_failed",
        "_sessions",
        "_pressed",
        "_list_base",
        "_target_note",
        "_target_synced",
        "_status_detail",
    )
    MODEL_METHODS = (
        "_fetch_rows",
        "_read_claims",
        "_sync_rows",
        "_show_summary",
        "_accepts_result",
        "_merge_base",
        "_base_phrase",
        "_row_state",
        "_row_label",
        "_row_tip",
        "_mark_sent",
    )

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        """Fill the hosted node with the merge board."""
        self._begin_build(tag_prefix)
        _ = width, height
        state = self.state()

        # WHEN shares the title. TARGET carries the base name, under the
        # caption, so the pin has its own row. REPO carries the lamp.
        # WORK_ORDER carries the depth field.
        when_pin = add_when_pin(
            tag_prefix,
            role="in",
            node="MergeResolver",
            on_pulse=self.poll_remote,
            caption="",
        )
        target_pin = add_target_pin(tag_prefix, role="in", node="MergeResolver", caption="")
        repo_pin = add_repo_pin(tag_prefix, role="in", node="MergeResolver", caption="")
        work_order_pin = add_work_order_pin(tag_prefix, role="out", node="MergeResolver", caption="")
        for pin in (when_pin, target_pin, repo_pin, work_order_pin):
            for spacer in dpg.get_item_children(pin, 1) or ():
                dpg.configure_item(spacer, show=False)
        self._seat_poll_pin(when_pin)
        layout.tooltip(when_pin, "poll the remote")
        layout.tooltip(target_pin, "base branch this board reads")
        layout.tooltip(work_order_pin, "work order")

        with self._layout:
            base_host = dpg.add_group(parent=target_pin)
            dpg.bind_item_theme(base_host, layout.node_body_theme())
            with layout.row(base_host, self._tag("base_row")):
                layout.status_line(
                    self._tag("base_row"),
                    self._tag("base_text"),
                    str(state["base_face"]),
                )
            head = dpg.add_group(parent=repo_pin)
            dpg.bind_item_theme(head, layout.node_body_theme())
            with layout.row(head, self._tag("status_row")):
                layout.lamp(
                    self._tag("status_row"),
                    self._tag("conn_light_dl"),
                    self._tag("conn_light"),
                    STATUS_FAIL,
                )
                # The sentence used to sit beside the lamp. The value stays.
                layout.status_line(
                    self._tag("status_row"),
                    self._tag("status_text"),
                    str(state["status"]),
                    show=False,
                )
                self._apply_status_tips(state)
            controls = dpg.add_group(parent=work_order_pin)
            dpg.bind_item_theme(controls, layout.node_body_theme())
            layout.list_row(
                controls,
                self._tag("controls_row"),
                [
                    (
                        "int",
                        layout.W_XS,
                        self._tag("max_depth"),
                        {
                            "default_value": int(state["max_depth"]),
                            "min_value": 1,
                            "max_value": MAX_DEPTH_LIMIT,
                            "min_clamped": True,
                            "max_clamped": True,
                            "callback": self._on_depth_changed,
                            "tooltip": "rows the board shows before it scrolls",
                        },
                    ),
                ],
            )
            body = dpg.add_node_attribute(parent=parent, attribute_type=dpg.mvNode_Attr_Static)
            dpg.bind_item_theme(body, layout.node_body_theme())
            # Reserved at MAX_DEPTH in _apply_layout so the node does not
            # resize as conflicts arrive. Extra rows scroll.
            layout.list_well(
                body, self._tag("issue_scroll"), int(state["max_depth"]), scope=layout.LayoutScope()
            )
            dpg.configure_item(self._tag("issue_scroll"), no_scrollbar=True)

        self._finish_build(parent)

    # --- public calls (the module functions below forward here) ------------------

    def list_tickets(self) -> list[dict[str, str]]:
        """LIST_TICKETS on the hosted model."""
        return list(self.request("LIST_TICKETS"))

    def send_ticket(self, ticket_id: object) -> bool:
        """SEND_TICKET on the hosted model: the row press."""
        self._before_press()
        return bool(self.request("SEND_TICKET", ticket_id=str(ticket_id)))

    def _on_row_pressed(self, sender, app_data, user_data: int) -> None:
        _ = sender, app_data
        self.send_ticket(user_data)

    # --- rendering ---------------------------------------------------------------

    def _render_board(self, state: dict[str, Any]) -> None:
        self._paint_status(str(state.get("status") or ""), state.get("tone"))
        self._apply_status_tips(state)
        self._render_rows(list(state.get("rows") or ()))

    def _apply_status_tips(self, state: Mapping[str, Any]) -> None:
        self._set_tip(self._tag("status_text"), str(state.get("status_tip") or ""))
        self._set_lamp_tip(str(state.get("lamp_tip") or ""))
        self._show_base(state)

    def _show_base(self, state: Mapping[str, Any]) -> None:
        """The TARGET row names the base. A long branch is shortened; the tip is whole."""
        tag = self._tag("base_text")
        if not dpg.does_item_exist(tag):
            return
        face = str(state.get("base_face") or "every base")
        dpg.set_value(tag, self._fit(face, tag, float(layout.W_M)))
        self._set_tip(tag, str(state.get("base_tip") or ""))

    def _add_row(self, row: dict[str, Any]) -> None:
        scroll = self._tag("issue_scroll")
        if not dpg.does_item_exist(scroll):
            return
        key = row["key"]
        scope = layout.LayoutScope()
        layout.list_row(
            scroll,
            self._tag(f"issue_row_{key}"),
            [
                (
                    "button",
                    layout.FLEX,
                    self._tag(f"issue_btn_{key}"),
                    {
                        "label": "",
                        "callback": self._on_row_pressed,
                        "user_data": key,
                    },
                ),
            ],
            scope=scope,
        )
        btn = self._tag(f"issue_btn_{key}")
        self._add_tip(btn, str(row.get("tip") or ""))
        dpg.bind_item_theme(btn, row_theme("MergeResolver"))
        dpg.configure_item(btn, enabled=bool(row.get("enabled")))
        self._row_layouts[key] = scope

    def _update_row(self, row: dict[str, Any], previous: dict[str, Any]) -> None:
        _ = previous
        btn = self._tag(f"issue_btn_{row['key']}")
        if dpg.does_item_exist(btn):
            dpg.configure_item(btn, enabled=bool(row.get("enabled")))
        self._set_tip(btn, str(row.get("tip") or ""))


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    """Module-level builder for FeSpec / SamDesk graph hosting."""
    MergeResolver(parameters).build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


def poll_remote(tag_prefix: str) -> None:
    """POLL_REMOTE. Fetch conflicting pulls on the hosted node ``tag_prefix``."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return
    node.poll_remote()


def list_tickets(tag_prefix: str) -> list[dict[str, str]]:
    """LIST_TICKETS. Conflicting pulls on the hosted board. Empty when nothing is hosted."""
    node = _LIVE.get(tag_prefix)
    return [] if node is None else node.list_tickets()


def send_ticket(tag_prefix: str, ticket_id: object) -> bool:
    """SEND_TICKET. Dispatch ``ticket_id`` from LIST_TICKETS."""
    node = _LIVE.get(tag_prefix)
    return False if node is None else node.send_ticket(ticket_id)


def read_parameters(tag_prefix: str) -> dict[str, str]:
    """Current parameter values of the instance hosted under ``tag_prefix``.

    The repo URL is not a parameter; it arrives on the REPO input.
    """
    node = _LIVE.get(tag_prefix)
    depth_tag = f"{tag_prefix}::max_depth"
    if node is None or not dpg.does_item_exist(depth_tag):
        return {}
    node._sync_depth_widget()
    return {PARAM_MAX_DEPTH: str(clamp_depth(node.hosted.parameters().get(PARAM_MAX_DEPTH)))}


_PREVIEW_ROWS = {
    "one": [GateRow(12, "Add widget tests", "", "cursor/add-widget-tests-ed2e", "dev")],
    "many": [
        GateRow(12, "Add widget tests", "", "cursor/add-widget-tests-ed2e", "dev"),
        GateRow(14, "Stream logs", "", "cursor/stream-logs-9a01", "dev"),
        GateRow(17, "Orphaned fork", "", "", "dev"),
    ],
    "long": [
        GateRow(
            131,
            "Rework the supervisor so every node restarts after a canvas reload",
            "",
            "cursor/rework-supervisor-restart-after-canvas-reload-and-graph-swap-6edf",
            "dev",
        )
    ],
}


def preview_fixtures(state: str) -> Optional[dict]:
    """Fake data for ``scripts/node_preview.py``. ``None``: state does not apply."""
    if state == "empty":
        return {}
    if state not in _PREVIEW_ROWS:
        return None
    rows = _PREVIEW_ROWS[state]

    def feed(tag_prefix: str) -> None:
        node = _LIVE.get(tag_prefix)
        if node is None:
            return
        node._stop.set()
        node._ui_queue.put(("conn", True))
        node._ui_queue.put(("sync", list(rows)))

    depth = max(DEFAULT_DEPTH, len(rows))
    return {"parameters": {PARAM_MAX_DEPTH: str(depth)}, "feed": feed}


def main() -> None:
    raise SystemExit(
        "Auto Integrate FE is graph-hosted. Drop it from the SamDesk Catalog."
    )


if __name__ == "__main__":
    main()
