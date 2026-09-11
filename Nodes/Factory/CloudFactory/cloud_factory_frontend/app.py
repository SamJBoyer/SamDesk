"""CloudFactory canvas monitor — queued WORK hashes and live agents."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

import dearpygui.dearpygui as dpg
import redis
from megadesk_contracts import (
    frame_pump,
    redis_connect,
    resolve_redis_url,
)
from megadesk_contracts.cables import add_work_pin, member_id_from_node
from megadesk_contracts.chrome import MUTED, SIGNAL, STATUS_LIVE, STATUS_OFF, STATUS_WARN
from megadesk_contracts.wire import cloud as wire
from megadesk_contracts.wire import work as work_wire
from megadesk_contracts.wire.factory import TERMINAL_STATUSES, is_terminal
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError

POLL_INTERVAL_SEC = 1.5
WORK_RECENT = 12
FINISHED_RECENT = 12
HASH_SCAN_COUNT = 100
LAMP_BLINK_SEC = 0.45

COLOR_OK = STATUS_LIVE
COLOR_ERR = STATUS_WARN
COLOR_DIM = MUTED
COLOR_BLUE = SIGNAL
COLOR_BLUE_DIM = STATUS_OFF

LAMP_ERROR = True
LAMP_STARTING = "starting"
LAMP_OK = False

_LIVE: dict[str, "CloudFactoryFE"] = {}


@dataclass
class OrderRow:
    entry_id: str
    order_id: str
    title: str
    model: str
    status: str
    label: str


@dataclass
class LiveRow:
    agent_id: str
    order_id: str
    title: str
    status: str
    label: str


class CloudFactoryFE:
    """CloudFactory monitor: queue, boot lamp, live agents, reject."""

    def __init__(self) -> None:
        self.redis_url = resolve_redis_url()
        self._root_tag = "primary"
        self._frame_registered = False
        self._last_poll = 0.0
        self._has_error = False
        self._starting = False
        self._redis: Optional[redis.Redis] = None
        self._orders: list[OrderRow] = []
        self._live: list[LiveRow] = []

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    def _connect_redis(self) -> bool:
        if self._redis is not None:
            try:
                self._redis.ping()
                return True
            except (RedisConnectionError, RedisTimeoutError, OSError, RedisError):
                self._redis = None
        try:
            client = redis_connect(
                self.redis_url,
                socket_connect_timeout=1.5,
                socket_timeout=2.0,
            )
            client.ping()
            self._redis = client
            return True
        except (RedisConnectionError, RedisTimeoutError, OSError, RedisError, ValueError):
            self._redis = None
            return False

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = 420,
        height: int = 160,
    ) -> None:
        self._root_tag = tag_prefix
        _ = width, height
        col_w = 176

        with dpg.group(parent=parent):
            with dpg.group(horizontal=True):
                with dpg.group():
                    dpg.add_text("queue", color=COLOR_DIM)
                    dpg.add_listbox(
                        items=["(loading…)"],
                        tag=self._tag("queue_list"),
                        num_items=2,
                        width=col_w,
                    )
                    dpg.add_button(
                        label="reject",
                        width=54,
                        height=20,
                        tag=self._tag("reject_btn"),
                        callback=self._on_reject,
                    )
                with dpg.drawlist(width=20, height=44):
                    dpg.draw_circle(
                        (10, 22),
                        8,
                        fill=COLOR_OK,
                        color=COLOR_OK,
                        tag=self._tag("error_lamp"),
                    )
                with dpg.group():
                    dpg.add_text("live", color=COLOR_DIM)
                    dpg.add_listbox(
                        items=["(loading…)"],
                        tag=self._tag("live_list"),
                        num_items=2,
                        width=-1,
                    )

        add_work_pin(tag_prefix, role="in", node="cloud_factory")
        dpg.set_item_user_data(parent, self.shutdown)
        self._poll(force=True)
        if not self._frame_registered:
            frame_pump.register(self._on_frame)
            self._frame_registered = True
        _LIVE[tag_prefix] = self

    def _on_frame(self) -> None:
        if not dpg.does_item_exist(self._root_tag):
            return
        self._poll()
        if self._starting and not self._has_error:
            self._paint_lamp()

    def shutdown(self) -> None:
        if self._frame_registered:
            frame_pump.unregister(self._on_frame)
            self._frame_registered = False
        self._redis = None
        _LIVE.pop(self._root_tag, None)

    def _scan_runs(self, client: redis.Redis) -> dict[str, dict[str, str]]:
        runs: dict[str, dict[str, str]] = {}
        try:
            for key in client.scan_iter(
                match=f"{wire.CLOUDRUN_PREFIX}*", count=HASH_SCAN_COUNT
            ):
                try:
                    agent_id = wire.agent_id_from_key(key)
                    parsed = wire.parse_cloudrun(client.hgetall(key))
                except ValueError:
                    continue
                runs[agent_id] = parsed
        except RedisError:
            return {}
        return runs

    def _finished_by_order(self, client: redis.Redis) -> dict[str, dict[str, str]]:
        try:
            entries = client.xrevrange(wire.CLOUDFINISHED_STREAM, count=FINISHED_RECENT)
        except RedisError:
            return {}
        by_order: dict[str, dict[str, str]] = {}
        for _entry_id, fields in entries:
            try:
                parsed = wire.parse_cloudfinished(fields)
            except ValueError:
                continue
            by_order.setdefault(parsed["order_id"], parsed)
        return by_order

    def _recent_orders(
        self,
        client: redis.Redis,
        runs_by_order: dict[str, dict[str, str]],
        finished_by_order: dict[str, dict[str, str]],
    ) -> list[OrderRow]:
        sink_id = member_id_from_node(self._root_tag)
        try:
            hashes = work_wire.list_work(client, sink_id=sink_id)
        except RedisError:
            return []
        # Seeds without a sink_id still show on this monitor (tests / leftovers).
        if sink_id:
            extras = [
                fields
                for fields in work_wire.list_work(client)
                if not str(fields.get("sink_id") or "").strip()
            ]
            seen = {str(item.get("order_id") or "") for item in hashes}
            for fields in extras:
                oid = str(fields.get("order_id") or "")
                if oid and oid not in seen:
                    hashes.append(fields)
                    seen.add(oid)
        hashes = hashes[:WORK_RECENT]
        rows: list[OrderRow] = []
        for fields in hashes:
            try:
                parsed = work_wire.cloud_order_from_work(fields)
            except ValueError:
                order_id = str(fields.get("order_id") or "")
                rows.append(
                    OrderRow(
                        entry_id=order_id or "?",
                        order_id=order_id,
                        title="?",
                        model="",
                        status="",
                        label=f"{order_id or '?'}  (unparseable)",
                    )
                )
                continue
            order_id = parsed["order_id"]
            run = runs_by_order.get(order_id) or {}
            done = finished_by_order.get(order_id) or {}
            status = str(run.get("status") or done.get("status") or "")
            pr_url = str(run.get("pr_url") or done.get("pr_url") or "")
            # Handed off to GitHub: do not show MegaDesk finished (or running).
            # Failures on CLOUDFINISHED stay visible.
            if pr_url and status not in {
                wire.STATUS_ERROR,
                wire.STATUS_CANCELLED,
                wire.STATUS_STARTUP_ERROR,
            }:
                status = ""
            short_id = order_id if len(order_id) <= 14 else order_id[:14]
            label = f"{short_id}  {parsed['title']}  {parsed['model']}"
            if status:
                label = f"{label}  {status}"
            rows.append(
                OrderRow(
                    entry_id=order_id,
                    order_id=order_id,
                    title=parsed["title"],
                    model=parsed["model"],
                    status=status,
                    label=label,
                )
            )
        return rows

    def _live_from_runs(self, runs: dict[str, dict[str, str]]) -> list[LiveRow]:
        rows: list[LiveRow] = []
        for agent_id, run in runs.items():
            status = run["status"]
            if is_terminal(status) or run["pr_url"]:
                continue
            short = agent_id if len(agent_id) <= 8 else agent_id[:8]
            rows.append(
                LiveRow(
                    agent_id=agent_id,
                    order_id=run["order_id"],
                    title=run["title"],
                    status=status,
                    label=f"{short}…  {status}  {run['title']}",
                )
            )
        rows.sort(key=lambda r: (r.status, r.agent_id))
        return rows

    def _poll(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_poll) < POLL_INTERVAL_SEC:
            return
        self._last_poll = now

        if not self._connect_redis():
            self._orders = []
            self._live = []
            self._has_error = True
            self._starting = False
            self._refresh_widgets()
            return

        client = self._redis
        assert client is not None

        try:
            runs = self._scan_runs(client)
            finished = self._finished_by_order(client)
            runs_by_order = {run["order_id"]: run for run in runs.values()}
            self._orders = self._recent_orders(client, runs_by_order, finished)
            self._live = self._live_from_runs(runs)
            self._has_error = any(
                (done.get("status") in {wire.STATUS_ERROR, wire.STATUS_STARTUP_ERROR})
                for done in finished.values()
            ) or any(
                run.get("status") in {wire.STATUS_ERROR, wire.STATUS_STARTUP_ERROR}
                for run in runs.values()
            )
            self._starting = any(o.order_id and not o.status for o in self._orders)
        except RedisError:
            self._redis = None
            self._has_error = True
            self._starting = False

        self._refresh_widgets()

    def _lamp_state(self) -> object:
        if self._has_error:
            return LAMP_ERROR
        if self._starting:
            return LAMP_STARTING
        return LAMP_OK

    def _lamp_color(self) -> tuple[int, int, int, int]:
        if self._has_error:
            return COLOR_ERR
        if self._starting:
            on = int(time.monotonic() / LAMP_BLINK_SEC) % 2 == 0
            return COLOR_BLUE if on else COLOR_BLUE_DIM
        return COLOR_OK

    def _paint_lamp(self) -> None:
        lamp = self._tag("error_lamp")
        if not dpg.does_item_exist(lamp):
            return
        color = self._lamp_color()
        dpg.configure_item(lamp, fill=color, color=color)
        dpg.set_item_user_data(lamp, self._lamp_state())

    def _refresh_widgets(self) -> None:
        self._paint_lamp()

        queue = self._tag("queue_list")
        if dpg.does_item_exist(queue):
            items = [w.label for w in self._orders] or ["(no WORK entries)"]
            dpg.configure_item(queue, items=items)

        live = self._tag("live_list")
        if dpg.does_item_exist(live):
            items = [h.label for h in self._live] or ["(no live agents)"]
            dpg.configure_item(live, items=items)

    def _on_reject(self, sender=None, app_data=None, user_data=None) -> None:
        if not self._connect_redis():
            return
        client = self._redis
        assert client is not None
        queue = self._tag("queue_list")
        if not dpg.does_item_exist(queue):
            return
        selected = str(dpg.get_value(queue) or "")
        row = next((order for order in self._orders if order.label == selected), None)
        if row is None or not row.order_id:
            return
        if row.status in TERMINAL_STATUSES:
            return
        agent_id = next(
            (live.agent_id for live in self._live if live.order_id == row.order_id),
            "",
        )
        try:
            client.xadd(
                wire.CLOUDFINISHED_STREAM,
                wire.cloudfinished_fields(
                    order_id=row.order_id,
                    status=wire.STATUS_CANCELLED,
                    agent_id=agent_id,
                ),
            )
        except RedisError:
            self._redis = None
            self._has_error = True
            self._paint_lamp()
            return
        self._poll(force=True)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = 420,
    height: int = 160,
) -> None:
    """Module-level builder for FeSpec / MegaDesk canvas hosting."""
    CloudFactoryFE().build_ui(
        parent, tag_prefix=tag_prefix, width=width, height=height
    )


def main() -> None:
    raise SystemExit(
        "CloudFactory FE is canvas-only. Drop it from the MegaDesk Catalog."
    )


if __name__ == "__main__":
    main()
