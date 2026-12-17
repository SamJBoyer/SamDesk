"""Branch Selector view: the lamp, the PR / Green / Red boxes, the depth field, the branch well.

Logic lives in ``branch_selector_model``: the branches and open pulls, the
filters, the status, and the press (TARGET, then WHEN). The view renders the
model's state and forwards input: a box sends ``SET_PR_BOX`` /
``SET_GREEN_BOX`` / ``SET_RED_BOX``, a row press ``SEND_TICKETS``, a row
right-click ``HIGHLIGHT_TICKET``, the depth field
``set_max_depth``. The pulsing of the lamp while a poll runs is view-only
motion.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts.chrome import (
    BUTTON,
    CONNECTION_LAMP_TIP,
    MUTED,
    PAPER,
    STATUS_FAIL,
    STATUS_OK,
    mix_rgba,
)
from samdesk_contracts.human_gate import (  # noqa: F401 - the model's GitHub reads resolve here first
    list_branches,
    list_open_prs,
    parse_github_repo,
)
from samdesk_ui import layout
from samdesk_ui.board import (
    PollBoard,
    clamp_depth,
    hide_pin_spacers,
    row_theme,
)
from samdesk_ui.cables import add_repo_pin, add_target_pin, add_when_pin

from branch_selector_model import (  # noqa: F401 - re-exported for older callers and tests
    LAMP_COLORS,
    PARAM_GREEN,
    PARAM_MAX_DEPTH,
    PARAM_PR,
    PARAM_RED,
    BranchRow,
    BranchSelectorModel,
    _flag,
    _read_result,
    _selected,
)

ROW_H = layout.ROW_H
DEFAULT_DEPTH = 2
MAX_DEPTH_LIMIT = 20
DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = (
    3 * ROW_H + layout.well_height(DEFAULT_DEPTH) + 4 * layout.ITEM_SPACING[1]
)

_LIVE: dict[str, "BranchSelector"] = {}


class BranchSelector(PollBoard):
    NODE = "BranchSelector"
    WELL = "branch_scroll"
    ROW_GROUP = "branch_row_{}"
    ROW_BUTTON = "branch_btn_{}"
    live = _LIVE
    model_class = BranchSelectorModel
    MODEL_FIELDS = (
        "_pr",
        "_green",
        "_red",
        "_branches",
        "_pulls",
        "_branch_etag",
        "_branch_etag_url",
        "_pr_etag",
        "_pr_etag_url",
        "_connected",
    )
    MODEL_METHODS = ("_visible", "_connected_line", "_on_filter")
    IMMEDIATE = ("client", "data")
    REBUILD_ON_ORDER = True

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        super().__init__(parameters)
        self._themes = False

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        """Fill the hosted node with the branch board."""
        self._begin_build(tag_prefix)
        _ = width, height
        state = self.state()

        # REPO sits on the status row, WHEN in is parked under the title, and
        # TARGET sits on the filter row. WHEN out sits with the well: the
        # cable list has that pin, beside the TARGET pin the sketch draws.
        repo_pin = add_repo_pin(tag_prefix, role="in", node="BranchSelector", caption="")
        when_in = add_when_pin(
            tag_prefix,
            role="in",
            node="BranchSelector",
            on_pulse=self.poll_remote,
            caption="",
        )
        target_pin = add_target_pin(tag_prefix, role="out", node="BranchSelector", caption="")
        when_out = add_when_pin(tag_prefix, role="out", node="BranchSelector", caption="")
        for pin in (repo_pin, when_in, target_pin, when_out):
            hide_pin_spacers(pin)
        self._seat_poll_pin(when_in)
        layout.tooltip(repo_pin, "repo input")
        layout.tooltip(when_in, "poll the remote")
        layout.tooltip(target_pin, "target — the chosen branch")
        layout.tooltip(when_out, "fires after the branch is broadcast")

        with self._layout:
            head = dpg.add_group(parent=repo_pin)
            dpg.bind_item_theme(head, layout.node_body_theme())
            with layout.row(head, self._tag("status_row")):
                layout.lamp(
                    self._tag("status_row"),
                    self._tag("conn_light_dl"),
                    self._tag("conn_light"),
                    STATUS_FAIL,
                    tooltip=CONNECTION_LAMP_TIP,
                )
                # The sentence used to sit beside the lamp. The value stays.
                layout.status_line(
                    self._tag("status_row"),
                    self._tag("status_text"),
                    str(state["status"]),
                    color=MUTED,
                    show=False,
                )

            controls = dpg.add_group(parent=target_pin, tag=self._tag("controls"))
            dpg.bind_item_theme(controls, layout.node_body_theme())
            with layout.row(controls, self._tag("filter_row")) as filters:
                # Boxes, not DPG checkboxes: a checkbox label does not double
                # with the node font, so the row would fail the zoom check.
                # These buttons are the PR / Green / Red boxes.
                self._box(filters, "pr_box", "PR", self._on_pr)
                layout.tooltip(self._tag("pr_box"), "only branches with an open pull request")
                self._box(filters, "green_box", "Green", self._on_green)
                layout.tooltip(self._tag("green_box"), "open pulls GitHub can merge")
                self._box(filters, "red_box", "Red", self._on_red)
                layout.tooltip(self._tag("red_box"), "open pulls with conflicts")
                dpg.add_text("max depth", parent=filters, tag=self._tag("depth_label"), color=MUTED)
                layout.int_input(
                    filters,
                    self._tag("max_depth"),
                    layout.W_XS,
                    tooltip="max depth — rows the board shows before it scrolls",
                    scope=self._layout,
                    default_value=int(state["max_depth"]),
                    min_value=1,
                    max_value=MAX_DEPTH_LIMIT,
                    min_clamped=True,
                    max_clamped=True,
                    callback=self._on_depth_changed,
                )

            body = dpg.add_group(parent=when_out)
            dpg.bind_item_theme(body, layout.node_body_theme())
            layout.list_well(
                body,
                self._tag("branch_scroll"),
                int(state["max_depth"]),
                scope=layout.LayoutScope(),
            )
            dpg.configure_item(self._tag("branch_scroll"), no_scrollbar=True)

        self._finish_build(parent)

    def _box(self, parent: str, suffix: str, label: str, callback) -> None:
        """One filter box. Width follows the label and is recorded for zoom."""
        tag = self._tag(suffix)
        width = layout.measure_label_width(label)
        layout.mark_label_width(tag)
        dpg.add_button(
            parent=parent,
            tag=tag,
            label=label,
            width=width,
            height=layout.ROW_H,
            callback=callback,
        )
        self._layout.record(tag, width, layout.ROW_H)

    def _box_themes(self) -> dict[str, str]:
        """Idle, and one lit face per box so a check is visible."""
        names = ("box_off", "box_pr", "box_green", "box_red")
        tags = {name: self._tag(name) for name in names}
        if dpg.does_item_exist(tags["box_off"]):
            return tags
        self._themes = True
        faces = {
            "box_off": BUTTON,
            "box_pr": mix_rgba(BUTTON, PAPER, 0.42),
            "box_green": mix_rgba(BUTTON, STATUS_OK, 0.62),
            "box_red": mix_rgba(BUTTON, STATUS_FAIL, 0.62),
        }
        for name, face in faces.items():
            with dpg.theme(tag=tags[name]):
                with dpg.theme_component(dpg.mvButton):
                    dpg.add_theme_color(dpg.mvThemeCol_Button, face)
                    dpg.add_theme_color(dpg.mvThemeCol_ButtonHovered, face)
                    dpg.add_theme_color(dpg.mvThemeCol_ButtonActive, face)
        return tags

    def shutdown(self) -> None:
        # Headless tests construct the node and shut it down with no Dear PyGui
        # context. Touching the context then segfaults, so themes are deleted
        # only after this instance created them.
        if self._themes:
            for suffix in ("box_off", "box_pr", "box_green", "box_red"):
                tag = self._tag(suffix)
                if dpg.does_item_exist(tag):
                    dpg.delete_item(tag)
        super().shutdown()

    # --- public calls (the module functions below forward here) ------------------

    def list_tickets(self) -> list[dict[str, object]]:
        """LIST_TICKETS on the hosted model."""
        return list(self.request("LIST_TICKETS"))

    def set_pr_box(self, value: object) -> bool:
        """SET_PR_BOX on the hosted model."""
        return bool(self.request("SET_PR_BOX", value=_flag(value)))

    def set_green_box(self, value: object) -> bool:
        """SET_GREEN_BOX on the hosted model. False while PR is off."""
        return bool(self.request("SET_GREEN_BOX", value=_flag(value)))

    def set_red_box(self, value: object) -> bool:
        """SET_RED_BOX on the hosted model. False while PR is off."""
        return bool(self.request("SET_RED_BOX", value=_flag(value)))

    def send_tickets(self, ticket_id: object) -> bool:
        """SEND_TICKETS on the hosted model: the row press."""
        self._before_press()
        return bool(self.request("SEND_TICKETS", ticket_id=str(ticket_id or "")))

    def highlight_ticket(self, ticket_id: object) -> bool:
        """HIGHLIGHT_TICKET on the hosted model: the row right-click."""
        self._before_press()
        return bool(self.request("HIGHLIGHT_TICKET", ticket_id=str(ticket_id or "")))

    def _on_pr(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        self.set_pr_box(not self._pr if not isinstance(app_data, bool) else app_data)

    def _on_green(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        self.set_green_box(not self._green if not isinstance(app_data, bool) else app_data)

    def _on_red(self, sender, app_data, user_data=None) -> None:
        _ = sender, user_data
        self.set_red_box(not self._red if not isinstance(app_data, bool) else app_data)

    def _on_pressed(self, sender, app_data, user_data: str) -> None:
        _ = sender, app_data
        self.send_tickets(user_data)

    def _on_right_click(self, sender, app_data, user_data: str) -> None:
        _ = sender, app_data
        self.highlight_ticket(user_data)

    # --- rendering ---------------------------------------------------------------

    def _render_board(self, state: dict[str, Any]) -> None:
        self._paint_status(str(state.get("status") or ""), state.get("tone"))
        self._paint_boxes(bool(state.get("pr")), bool(state.get("green")), bool(state.get("red")))
        self._render_rows(list(state.get("rows") or ()))

    def _paint_boxes(self, pr: bool, green: bool, red: bool) -> None:
        if not dpg.does_item_exist(self._tag("pr_box")):
            return
        themes = self._box_themes()
        chosen = {
            "pr_box": themes["box_pr"] if pr else themes["box_off"],
            "green_box": themes["box_green"] if green else themes["box_off"],
            "red_box": themes["box_red"] if red else themes["box_off"],
        }
        enabled = {"pr_box": True, "green_box": pr, "red_box": pr}
        for suffix, theme in chosen.items():
            tag = self._tag(suffix)
            if not dpg.does_item_exist(tag):
                continue
            dpg.configure_item(tag, enabled=enabled[suffix])
            dpg.bind_item_theme(tag, theme)

    def _flex_cells(self) -> tuple:
        return (layout.LAMP,)

    def _add_row(self, row: dict[str, Any]) -> None:
        parent = self._tag(self.WELL)
        if not dpg.does_item_exist(parent):
            return
        scope = layout.LayoutScope()
        token = row["key"]
        layout.list_row(
            parent,
            self._tag(f"branch_row_{token}"),
            [
                (
                    "lamp",
                    layout.LAMP,
                    self._tag(f"branch_lamp_{token}"),
                    {
                        "dot": self._tag(f"branch_lamp_dot_{token}"),
                        "color": LAMP_COLORS.get(str(row.get("lamp")), MUTED),
                        "tooltip": str(row.get("lamp_tip") or ""),
                    },
                ),
                (
                    "button",
                    layout.FLEX,
                    self._tag(f"branch_btn_{token}"),
                    {
                        "label": "",
                        "callback": self._on_pressed,
                        "user_data": row["branch"],
                    },
                ),
            ],
            scope=scope,
        )
        btn = self._tag(f"branch_btn_{token}")
        dpg.bind_item_theme(btn, row_theme(self.NODE))
        registry = f"{btn}::handlers"
        if dpg.does_item_exist(registry):
            dpg.delete_item(registry)
        with dpg.item_handler_registry(tag=registry):
            dpg.add_item_clicked_handler(
                button=dpg.mvMouseButton_Right,
                callback=self._on_right_click,
                user_data=row["branch"],
            )
        dpg.bind_item_handler_registry(btn, registry)
        self._add_tip(btn, str(row.get("tip") or ""))
        self._row_layouts[token] = scope

    def _drop_row(self, key: Any) -> None:
        registry = f"{self._tag(f'branch_btn_{key}')}::handlers"
        if dpg.does_item_exist(registry):
            dpg.delete_item(registry)
        super()._drop_row(key)

    def _update_row(self, row: dict[str, Any], previous: dict[str, Any]) -> None:
        _ = previous
        key = row["key"]
        self._drop_row(key)
        self._drawn[key] = row
        self._add_row(row)
        if self._zoom != 1.0 and key in self._row_layouts:
            self._row_layouts[key].apply_zoom(self._zoom)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> BranchSelector:
    node = BranchSelector(parameters)
    node.build_ui(parent, tag_prefix=tag_prefix, width=width, height=height)
    return node


def _hosted(tag_prefix: str) -> Optional[BranchSelector]:
    return _LIVE.get(tag_prefix)


def set_pr_box(tag_prefix: str, value: object) -> bool:
    """SET_PR_BOX. Check or clear the PR filter."""
    node = _hosted(tag_prefix)
    return False if node is None else node.set_pr_box(value)


def set_green_box(tag_prefix: str, value: object) -> bool:
    """SET_GREEN_BOX. False while PR is off."""
    node = _hosted(tag_prefix)
    return False if node is None else node.set_green_box(value)


def set_red_box(tag_prefix: str, value: object) -> bool:
    """SET_RED_BOX. False while PR is off."""
    node = _hosted(tag_prefix)
    return False if node is None else node.set_red_box(value)


def list_tickets(tag_prefix: str) -> list[dict[str, object]]:
    """LIST_TICKETS. Branches on the board. ``id`` is the branch name."""
    node = _hosted(tag_prefix)
    return [] if node is None else node.list_tickets()


def send_tickets(tag_prefix: str, ticket_id: object) -> bool:
    """SEND_TICKETS. Broadcast ``ticket_id``, then fire WHEN."""
    node = _hosted(tag_prefix)
    return False if node is None else node.send_tickets(ticket_id)


def highlight_ticket(tag_prefix: str, ticket_id: object) -> bool:
    """HIGHLIGHT_TICKET. Put ``ticket_id`` on TARGET without firing WHEN."""
    node = _hosted(tag_prefix)
    return False if node is None else node.highlight_ticket(ticket_id)


def poll_remote(tag_prefix: str) -> None:
    """POLL_REMOTE. Fetch branches and open pulls once."""
    node = _hosted(tag_prefix)
    if node is not None:
        node.poll_remote()


def read_parameters(tag_prefix: str) -> dict[str, str]:
    """Current box and depth values of the instance hosted under ``tag_prefix``.

    The boxes are the model's checks (the theme shows the same bit). The depth
    field is read first, in case a tool set it with no callback. The repo URL
    is not a parameter; it arrives on the REPO input.
    """
    node = _LIVE.get(tag_prefix)
    depth = f"{tag_prefix}::max_depth"
    if node is None or not dpg.does_item_exist(depth):
        return {}
    node._sync_depth_widget()
    values = node.hosted.parameters()
    return {
        PARAM_PR: values.get(PARAM_PR, "0"),
        PARAM_GREEN: values.get(PARAM_GREEN, "0"),
        PARAM_RED: values.get(PARAM_RED, "0"),
        PARAM_MAX_DEPTH: str(clamp_depth(values.get(PARAM_MAX_DEPTH))),
    }


_PREVIEW_ROWS = {
    "one": [BranchRow("feature/widget", 41, True)],
    "many": [
        BranchRow("feature/widget", 41, True),
        BranchRow("feature/conflict", 50, False),
        BranchRow("feature/scoring", 88, None),
    ],
    "long": [
        BranchRow(
            "cursor/rework-the-supervisor-so-every-node-restarts-after-a-reload",
            131,
            True,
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
        pulls = {
            row.branch: (int(row.pr), row.mergeable)
            for row in rows
            if row.pr is not None
        }
        with node._state_lock:
            node._branches = [row.branch for row in rows]
            node._pulls = pulls
        node._ui_queue.put(("ready", None))

    depth = max(DEFAULT_DEPTH, len(rows))
    return {
        "parameters": {PARAM_PR: "1", PARAM_MAX_DEPTH: str(depth)},
        "feed": feed,
    }


def main() -> None:
    raise SystemExit(
        "Branch Selector is graph-hosted. Drop it from the SamDesk catalog."
    )


if __name__ == "__main__":
    main()
