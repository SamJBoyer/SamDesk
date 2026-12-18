"""ClaudeCodeFactory canvas view: the Cursor Cloud Factory's board with an agents row.

Logic lives in ``claude_code_model`` (on ``samdesk_contracts.runner.factory``):
the Redis reads, the three lists, dismiss, the depth, the agents count, the MODEL
pin check, the agent-host check, the failure reasons, and the actions. This
module draws the model's state and forwards input, on the same three wells as
CursorCloudFactory (it reuses that view). What it adds: the ``model`` pin whose
label turns red when the cabled model is not an Anthropic one, an agents field
(``MAX_AGENTS``), a lamp that says why agent-host cannot take a job, and a failed
row's reason on its tooltip.

None of the factory's follow-up is here, or in the model: the back-end
(``ClaudeCodeManager``) launches, follows, links the pull to its issue and
records the outcome.
"""

from __future__ import annotations

import sys
from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from cloud_factory_frontend.app import (
    BOARD_HEIGHT as _BOARD_HEIGHT,
    FACTORY_BOARD_W,
    MAX_DEPTH_LIMIT,
    PARAM_MAX_DEPTH,
    CursorCloudFactoryFE,
    _clamp_depth,
    _model_field,
    _tooltip,
)
from samdesk_contracts import redis_connect  # noqa: F401 - the model resolves it here (io_name)
from samdesk_contracts.chrome import MUTED, STATUS_FAIL
from samdesk_contracts.wire.factory import STATUS_ERROR
from samdesk_ui import layout
from samdesk_ui.cables import add_model_pin, connected_model

from claude_code_model import (
    MAX_AGENTS_LIMIT,
    NODE_NAME,
    PARAM_MAX_AGENTS,
    SETTINGS,
    ClaudeCodeFactoryModel,
    LiveRow,
    OrderRow,
    clamp_agents,
)

# Same three wells as the Cursor Cloud Factory, plus the agents row above them.
DEFAULT_WIDTH = FACTORY_BOARD_W + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = _BOARD_HEIGHT + layout.ROW_H + layout.ITEM_SPACING[1]

MODEL_WORD = "model"
LAMP_CAPTION = "claude code"
_LIVE: dict[str, "ClaudeCodeFactoryFE"] = {}


def _read_input(tag_prefix: str, pin: str) -> Any:
    """The model's value inputs, read through this module (tests patch ``connected_model``)."""
    if pin == "model":
        return connected_model(tag_prefix) or None
    return None


class ClaudeCodeFactoryFE(CursorCloudFactoryFE):
    """Cursor Cloud Factory board plus the agents field and the MODEL pin's fault."""

    model_class = ClaudeCodeFactoryModel

    _reasons = _model_field(
        "reasons",
        "Why a failed order failed (order id to text).",
        lambda state: dict(state.get("reasons") or {}),
    )

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        # A mapping, even an empty one, opts into depth and the agents row.
        super().__init__({} if parameters is None else parameters)
        self._side_lamp = False
        self._agents_drawn: Optional[int] = None
        self._pin_drawn: Optional[str] = None
        self._lamp_drawn: Optional[str] = None

    def _hosted_options(self) -> dict[str, Any]:
        return {"io": sys.modules[__name__], "reader": _read_input}

    # --- older names ---------------------------------------------------------------

    @property
    def _max_agents(self) -> int:
        return clamp_agents(self.state().get("max_agents") or 1)

    @property
    def _pin_fault(self) -> str:
        return str(self.state().get("pin_fault") or "")

    @property
    def _host_fault(self) -> str:
        return str(self.state().get("host_fault") or "")

    def _settings(self) -> dict[str, str]:
        raw = self.state().get("settings")
        return {name: str((raw or {}).get(name) or "") for name in SETTINGS}

    def _pin_node(self) -> str:
        return NODE_NAME

    def _lamp_caption(self) -> str:
        return LAMP_CAPTION

    def _top_reserve(self) -> int:
        return layout.fitted_row_height(self._zoom) + self._px(layout.ITEM_SPACING[1])

    # --- the top row: depth, agents, lamp ----------------------------------------------

    def _build_top(self) -> None:
        parent = self._top_parent
        if not parent or not dpg.does_item_exist(parent):
            parent = self._tag("board")
        if not dpg.does_item_exist(parent):
            parent = self._content_parent
        cells: list[tuple] = []
        if self._depth_enabled:
            self._depth_drawn = self._max_depth
            cells.append(
                (
                    "int",
                    layout.W_XS,
                    self._tag("max_depth"),
                    {
                        "default_value": self._max_depth,
                        "min_value": 1,
                        "max_value": MAX_DEPTH_LIMIT,
                        "min_clamped": True,
                        "max_clamped": True,
                        "callback": self._on_depth_changed,
                        "tooltip": "rows the queue shows before it scrolls",
                    },
                )
            )
        self._agents_drawn = self._max_agents
        cells.append(
            (
                "int",
                layout.W_XS,
                self._tag("max_agents"),
                {
                    "default_value": self._agents_drawn,
                    "min_value": 1,
                    "max_value": MAX_AGENTS_LIMIT,
                    "min_clamped": True,
                    "max_clamped": True,
                    "callback": self._on_agents_changed,
                    "tooltip": (
                        f"live Claude Code runs at once, 1 to {MAX_AGENTS_LIMIT} (agent-host's slots). "
                        "Read when the back-end starts."
                    ),
                },
            )
        )
        cells.append(("spacer", layout.FLEX, self._tag("top_gap"), {}))
        cells.append(
            (
                "lamp",
                layout.LAMP,
                self._tag("error_lamp_dl"),
                {"dot": self._tag("error_lamp"), "tooltip": self._lamp_caption()},
            )
        )
        layout.list_row(
            parent,
            self._tag("agents_row"),
            cells,
            total=FACTORY_BOARD_W,
            scope=self._layout,
        )
        dpg.bind_item_theme(self._tag("agents_row"), layout.node_body_theme())
        self._lamp_drawn = None

    # --- the MODEL pin -------------------------------------------------------------------

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        _LIVE[tag_prefix] = self
        super().build_ui(parent, tag_prefix=tag_prefix, width=width, height=height)
        # The parent board registers itself on the CursorCloudFactory map. This
        # node answers the same methods, but only through its own map.
        from cloud_factory_frontend.app import _LIVE as factory_live

        factory_live.pop(self._root_tag, None)
        _LIVE[self._root_tag] = self
        pin = add_model_pin(tag_prefix, role="in", node=NODE_NAME, caption=MODEL_WORD)
        siblings = dpg.get_item_children(tag_prefix, slot=1) or []
        body = self._tag("body")
        if dpg.does_item_exist(body):
            dpg.move_item(pin, parent=tag_prefix, before=body)
        elif len(siblings) > 1 and siblings[1] != pin:
            dpg.move_item(pin, parent=tag_prefix, before=siblings[1])
        self._pin_drawn = None
        self._draw_pin_fault()

    def shutdown(self) -> None:
        super().shutdown()
        _LIVE.pop(self._root_tag, None)

    def render(self, state: dict[str, Any]) -> None:
        super().render(state)
        self._draw_pin_fault()
        self._draw_agents()
        self._draw_lamp_tip()

    def _draw_pin_fault(self) -> None:
        """The pin's label says the cabled model cannot run here (red), else it is quiet."""
        label = f"{self._pin_tag()}::label"
        if not dpg.does_item_exist(label):
            return
        fault = self._pin_fault
        if fault == self._pin_drawn:
            return
        dpg.set_value(label, f"{MODEL_WORD}: not anthropic" if fault else MODEL_WORD)
        dpg.configure_item(label, color=STATUS_FAIL if fault else MUTED)
        _tooltip(
            label,
            fault or "anthropic:<id>. The order's own model is what launches.",
            text_tag=f"{label}::tip_text",
        )
        self._pin_drawn = fault

    def _pin_tag(self) -> str:
        from samdesk_ui.cables import pin_tag

        return pin_tag(self._root_tag, "model", "in")

    def _draw_lamp_tip(self) -> None:
        """The node lamp's hover text says why agent-host cannot take a job, when it cannot."""
        hover = f"{self._tag('error_lamp_dl')}::hover"
        fault = self._host_fault
        if fault == self._lamp_drawn or not dpg.does_item_exist(hover):
            return
        _tooltip(
            hover,
            f"{LAMP_CAPTION}: {fault}" if fault else LAMP_CAPTION,
            text_tag=self._tag("lamp_tip_text"),
        )
        self._lamp_drawn = fault

    # --- the agents count ----------------------------------------------------------------

    def _draw_agents(self) -> None:
        tag = self._tag("max_agents")
        agents = self._max_agents
        if agents != self._agents_drawn and dpg.does_item_exist(tag) and not dpg.is_item_active(tag):
            dpg.set_value(tag, agents)
        self._agents_drawn = agents

    def _on_agents_changed(self, sender=None, app_data=None, user_data=None) -> None:
        _ = user_data
        raw = app_data if app_data is not None else (dpg.get_value(sender) if sender else 1)
        self._send_agents(raw)

    def _send_agents(self, raw: Any) -> None:
        tag = self._tag("max_agents")
        shown = clamp_agents(self.request("set_max_agents", agents=clamp_agents(raw)))
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, shown)
        self._agents_drawn = shown

    def _forward_agents_edit(self) -> None:
        """A count set on the widget with no callback (a tool's ``set_value``) reaches the model."""
        tag = self._tag("max_agents")
        if not dpg.does_item_exist(tag) or dpg.is_item_active(tag):
            return
        typed = clamp_agents(dpg.get_value(tag))
        if typed != self._agents_drawn and typed != self._max_agents:
            self._send_agents(typed)

    def frame(self, dt: float) -> None:
        self._forward_agents_edit()
        super().frame(dt)

    # --- a failed row says why --------------------------------------------------------------

    def _title_tip(self, kind: str, title: str, status: str, key: str = "") -> str:
        tip = super()._title_tip(kind, title, status, key)
        reason = self._reasons.get(key, "") if kind == "complete" else ""
        if reason and status == STATUS_ERROR:
            return f"{tip} · {reason}"
        return tip


def _fe(tag_prefix: str) -> Optional[ClaudeCodeFactoryFE]:
    return _LIVE.get(tag_prefix)


def list_queued_orders(tag_prefix: str) -> list[dict[str, str]]:
    """LIST_QUEUED_ORDERS — orders waiting for a Claude Code run."""
    fe = _fe(tag_prefix)
    return [] if fe is None else fe.list_queued_orders()


def list_running_cloud_agents(tag_prefix: str) -> list[dict[str, str]]:
    """LIST_RUNNING_CLOUD_AGENTS — runs that are running now."""
    fe = _fe(tag_prefix)
    return [] if fe is None else fe.list_running_cloud_agents()


def abort_cloud_agent(tag_prefix: str, agent_id: str) -> bool:
    """ABORT_CLOUD_AGENT — file an agent_id from LIST_RUNNING_CLOUD_AGENTS as failed."""
    fe = _fe(tag_prefix)
    return False if fe is None else fe.abort_cloud_agent(agent_id)


def remove_queued_order(tag_prefix: str, order_id: str) -> bool:
    """REMOVE_QUEUED_ORDER — refuse an order_id from LIST_QUEUED_ORDERS."""
    fe = _fe(tag_prefix)
    return False if fe is None else fe.remove_queued_order(order_id)


def list_completed_orders(tag_prefix: str) -> list[dict[str, str]]:
    """LIST_COMPLETED_ORDERS — orders that finished, failed, or were cancelled, with the reason for a failure."""
    fe = _fe(tag_prefix)
    return [] if fe is None else fe.list_completed_orders()


def dismiss_completed_order(tag_prefix: str, order_id: str) -> bool:
    """DISMISS_COMPLETED_ORDER — remove an order_id from LIST_COMPLETED_ORDERS."""
    fe = _fe(tag_prefix)
    return False if fe is None else fe.dismiss_completed_order(order_id)


def set_max_depth(tag_prefix: str, depth: int) -> int:
    """The depth field's view input (not public API)."""
    fe = _fe(tag_prefix)
    return _clamp_depth(depth) if fe is None else int(fe.request("set_max_depth", depth=depth))


def set_max_agents(tag_prefix: str, agents: int) -> int:
    """The agents field's view input (not public API)."""
    fe = _fe(tag_prefix)
    if fe is None:
        return clamp_agents(agents)
    return clamp_agents(fe.request("set_max_agents", agents=clamp_agents(agents)))


def read_parameters(tag_prefix: str) -> dict[str, str]:
    """Current parameters of the instance hosted under ``tag_prefix`` (the model's).

    The graph keeps exactly what this returns, so it names every declared parameter:
    the ones with no widget (``RUN_TIMEOUT_MIN``, ``MAX_TURNS``) come from the model.
    """
    fe = _fe(tag_prefix)
    if fe is None:
        return {}
    out = {name: value for name, value in fe._settings().items() if value}
    if dpg.does_item_exist(f"{tag_prefix}::max_agents"):
        fe._forward_agents_edit()
        out[PARAM_MAX_AGENTS] = str(fe._max_agents)
    if dpg.does_item_exist(f"{tag_prefix}::max_depth"):
        fe._forward_depth_edit()
        out[PARAM_MAX_DEPTH] = str(fe._max_depth)
    return out


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    """Module-level builder for FeSpec / SamDesk canvas hosting."""
    ClaudeCodeFactoryFE({} if parameters is None else parameters).build_ui(
        parent, tag_prefix=tag_prefix, width=width, height=height
    )


def bind_build(parameters: Optional[Mapping[str, str]] = None):
    """FeSpec ``build`` closed over the parameters a graph saved for this member."""
    values = {} if parameters is None else parameters

    def build(parent: str, **kwargs: object) -> None:
        build_ui(parent, parameters=values, **kwargs)

    return build


def preview_fixtures(state: str):
    """Fake rows for ``scripts/node_preview.py``. ``None``: state does not apply."""
    from samdesk_contracts.wire import claude_code as wire

    queued = {
        "one": [OrderRow("ord-1", "Document the pump", "")],
        "many": [
            OrderRow("ord-1", "Document the pump", ""),
            OrderRow("ord-2", "Fix the intake", ""),
        ],
        "long": [
            OrderRow(
                "ord-long",
                "Rework the supervisor so every node restarts after a canvas reload",
                "",
            )
        ],
    }
    running = {
        "one": [],
        "many": [LiveRow("cc-ord-9", "ord-9", "Stream the logs", wire.STATUS_RUNNING)],
        "long": [],
    }
    completed = {
        "one": [OrderRow("ord-done", "Ship the valve", wire.STATUS_FINISHED)],
        "many": [
            OrderRow("ord-done", "Ship the valve", wire.STATUS_FINISHED),
            OrderRow("ord-fail", "Lost the intake", STATUS_ERROR),
        ],
        "long": [
            OrderRow(
                "ord-done-long",
                "Close out the supervisor reload after the canvas comes back",
                wire.STATUS_FINISHED,
            )
        ],
    }
    if state not in queued:
        return None

    def feed(tag_prefix: str) -> None:
        node = _LIVE.get(tag_prefix)
        if node is None:
            return
        node._poll = lambda force=False: None
        node._orders = list(queued[state])
        node._live = list(running[state])
        node._completed = list(completed[state])
        node._dismissed = set()
        node._reasons = {"ord-fail": "Claude usage limit: resets 5pm"} if state == "many" else {}
        node._link_down = False
        node._has_error = False
        node._selected_queue = node._orders[0].order_id if node._orders else ""
        node._selected_live = node._live[0].agent_id if node._live else ""
        node._selected_complete = node._completed[0].order_id if node._completed else ""
        node._refresh_widgets()

    return {"feed": feed}


def main() -> None:
    raise SystemExit(
        "ClaudeCodeFactory FE is canvas-only. Drop it from the SamDesk Catalog."
    )


if __name__ == "__main__":
    main()
