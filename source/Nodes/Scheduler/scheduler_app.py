"""Scheduler board — hold WORK and release it one job at a time, or all at once."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Mapping, Optional

import dearpygui.dearpygui as dpg
import redis
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError
from samdesk_contracts import (
    clear_fe_error,
    coerce_parameters,
    layout,
    log_fe_error,
    redis_connect,
    resolve_redis_url,
)
from samdesk_contracts.cables import (
    add_work_pin,
    connected_work_sinks,
    current_graph,
    member_id_from_node,
)
from samdesk_contracts.chrome import MUTED, STATUS_FAIL, STATUS_OK, STATUS_PENDING, STATUS_WARN
from samdesk_contracts.wire import schedule as sched_wire

POLL_INTERVAL_SEC = 1.0
LAMP_BLINK_SEC = 0.45
DEFAULT_SLOTS = 2
PARAM_MODE = "MODE"
PARAM_MAX_DEPTH = "MAX_DEPTH"
DEFAULT_DEPTH = DEFAULT_SLOTS
MAX_DEPTH_LIMIT = 20
MODE_OPTIONS = (sched_wire.MODE_SERIAL, sched_wire.MODE_PARALLEL)

WELL_W = layout.W_XL
DEFAULT_WIDTH = WELL_W + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = (
    layout.ROW_H
    + layout.well_height(DEFAULT_SLOTS)
    + layout.ROW_H
    + 2 * layout.ITEM_SPACING[1]
    + 2 * layout.NODE_PADDING[1]
)

COLOR_OK = STATUS_OK
COLOR_ERR = STATUS_FAIL
COLOR_WAIT = STATUS_PENDING
COLOR_BLOCK = STATUS_WARN
COLOR_DIM = MUTED
ELLIPSIS = "…"

_LIVE: dict[str, "SchedulerFE"] = {}


def _clamp_depth(value: object) -> int:
    try:
        depth = int(value)
    except (TypeError, ValueError):
        return DEFAULT_DEPTH
    return max(1, min(MAX_DEPTH_LIMIT, depth))


def _chosen_mode(value: object) -> str:
    return sched_wire.parse_mode(value)


def _short(text: str, limit: int = 28) -> str:
    line = " ".join((text or "").split())
    if len(line) <= limit:
        return line
    return line[: max(1, limit - 1)].rstrip() + ELLIPSIS


def _job_tip(job: Mapping[str, str]) -> str:
    title = job.get("title") or "untitled"
    status = job.get("status") or sched_wire.STATUS_WAITING
    after = job.get("after") or ""
    if status == sched_wire.STATUS_BLOCKED and after:
        return f"{title} · waits for {after}"
    if status == sched_wire.STATUS_RUNNING:
        return f"{title} · released"
    if status == sched_wire.STATUS_DONE:
        return f"{title} · finished"
    if status == sched_wire.STATUS_FAILED:
        return f"{title} · failed"
    if after:
        return f"{title} · after {after}"
    return title


def _job_color(status: str, now: float) -> tuple[int, int, int, int]:
    if status == sched_wire.STATUS_RUNNING:
        on = int(now / LAMP_BLINK_SEC) % 2 == 0
        return COLOR_WAIT if on else MUTED
    if status == sched_wire.STATUS_DONE:
        return COLOR_OK
    if status == sched_wire.STATUS_FAILED:
        return COLOR_ERR
    if status == sched_wire.STATUS_BLOCKED:
        return COLOR_BLOCK
    return COLOR_DIM


@dataclass
class JobRow:
    order_id: str
    title: str
    status: str
    after: str
    outbound_id: str
    issue: str


class SchedulerFE:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        values = coerce_parameters(parameters)
        self.redis_url = resolve_redis_url()
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._mode = _chosen_mode(values.get(PARAM_MODE, sched_wire.MODE_SERIAL))
        self._max_depth = _clamp_depth(values.get(PARAM_MAX_DEPTH) or DEFAULT_DEPTH)
        self._jobs: list[JobRow] = []
        self._selected = ""
        self._redis: Optional[redis.Redis] = None
        self._last_poll = 0.0
        self._zoom = 1.0
        self._link_down = False

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    def _sink_id(self) -> str:
        return member_id_from_node(self._root_tag)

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
        bus = current_graph()
        if bus is not None:
            self._zoom = float(getattr(bus, "zoom", 1.0) or 1.0)

        work_in = add_work_pin(tag_prefix, role="in", node="scheduler", caption="")
        for spacer in dpg.get_item_children(work_in, 1) or ():
            dpg.configure_item(spacer, show=False)
        layout.tooltip(work_in, "work sink")

        with self._layout:
            head = dpg.add_group(parent=work_in)
            dpg.bind_item_theme(head, layout.node_body_theme())
            layout.list_row(
                head,
                self._tag("head"),
                [
                    (
                        "combo",
                        layout.FLEX,
                        self._tag("mode"),
                        {
                            "items": list(MODE_OPTIONS),
                            "default_value": self._mode,
                            "callback": self._on_mode,
                            "tooltip": "serial holds the next job · parallel forwards now",
                        },
                    ),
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
                            "callback": self._on_depth,
                            "tooltip": "rows the queue shows before it scrolls",
                        },
                    ),
                    (
                        "lamp",
                        layout.LAMP,
                        self._tag("stat_dl"),
                        {
                            "dot": self._tag("stat"),
                            "color": COLOR_DIM,
                            "tooltip": "queue lamp",
                        },
                    ),
                ],
            )
            with dpg.node_attribute(
                parent=parent, attribute_type=dpg.mvNode_Attr_Static
            ) as body:
                dpg.bind_item_theme(body, layout.node_body_theme())
                well = layout.list_well(
                    body,
                    self._tag("queue"),
                    DEFAULT_SLOTS,
                    width=WELL_W,
                    scope=self._layout,
                )
                dpg.bind_item_theme(well, layout.node_body_theme())
                layout.tooltip(self._tag("queue"), "held jobs")
                layout.button(
                    body,
                    self._tag("remove"),
                    "remove",
                    WELL_W,
                    tooltip="drop the selected job before it is released",
                    callback=self._on_remove,
                    scope=self._layout,
                )
            work_out = add_work_pin(tag_prefix, role="out", node="scheduler", caption="")
            for spacer in dpg.get_item_children(work_out, 1) or ():
                dpg.configure_item(spacer, show=False)
            layout.tooltip(work_out, "work source")

        dpg.set_item_user_data(parent, self.attach())
        _LIVE[tag_prefix] = self
        self._write_mode()
        self._write_targets()
        self._poll(force=True)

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
            self.shutdown()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def evaluate(self, dt: float) -> None:
        _ = dt
        self._write_targets()
        self._poll()
        self._paint_lamps()

    def shutdown(self) -> None:
        self._redis = None
        _LIVE.pop(self._root_tag, None)

    def list_jobs(self) -> list[dict[str, str]]:
        return [
            {
                "id": row.order_id,
                "title": row.title,
                "status": row.status,
                "after": row.after,
                "outbound": row.outbound_id,
                "issue": row.issue,
            }
            for row in self._jobs
        ]

    def set_mode(self, mode: str) -> bool:
        chosen = _chosen_mode(mode)
        self._mode = chosen
        tag = self._tag("mode")
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, chosen)
        return self._write_mode()

    def release_job(self, job_id: str) -> bool:
        order_id = str(job_id or "").strip()
        row = next((item for item in self._jobs if item.order_id == order_id), None)
        if row is None or row.status in sched_wire.TERMINAL_JOBS:
            return False
        if row.outbound_id:
            return False
        if not self._connect_redis():
            return False
        assert self._redis is not None
        try:
            from SchedulerManager.manager import SchedulerManager

            manager = SchedulerManager(redis=self._redis, sink_id=self._sink_id())
            manager.force_release(order_id)
            manager.poll_once()
        except Exception as exc:
            log_fe_error("scheduler", f"release failed: {exc}", exc, instance=self._root_tag)
            return False
        self._poll(force=True)
        return True

    def remove_job(self, job_id: str) -> bool:
        order_id = str(job_id or "").strip()
        row = next((item for item in self._jobs if item.order_id == order_id), None)
        if row is None or row.outbound_id:
            return False
        if not self._connect_redis():
            return False
        assert self._redis is not None
        try:
            from SchedulerManager.manager import SchedulerManager

            manager = SchedulerManager(redis=self._redis, sink_id=self._sink_id())
            manager._requeue_open_orders()
            ok = manager.remove_job(order_id)
        except Exception as exc:
            log_fe_error("scheduler", f"remove failed: {exc}", exc, instance=self._root_tag)
            return False
        if order_id == self._selected:
            self._selected = ""
        self._poll(force=True)
        return ok

    def _on_mode(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, user_data
        self.set_mode(str(app_data or self._mode))

    def _on_depth(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, user_data
        self._max_depth = _clamp_depth(app_data)
        self._refresh_widgets()

    def _on_remove(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        if self._selected:
            self.remove_job(self._selected)

    def _on_job(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data
        order_id = str(user_data or "").strip()
        if not order_id:
            return
        self._selected = order_id
        row = next((item for item in self._jobs if item.order_id == order_id), None)
        if row is None:
            return
        if row.status in {sched_wire.STATUS_WAITING, sched_wire.STATUS_BLOCKED}:
            self.release_job(order_id)
        self._refresh_widgets()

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
        except (RedisConnectionError, RedisTimeoutError, OSError, RedisError, ValueError) as exc:
            self._redis = None
            log_fe_error("scheduler", f"Redis unavailable: {exc}", exc, instance=self._root_tag)
            return False

    def _write_mode(self) -> bool:
        if not self._connect_redis():
            return False
        assert self._redis is not None
        sink = self._sink_id()
        if not sink:
            return False
        try:
            self._redis.hset(sched_wire.mode_key(sink), mapping={"mode": self._mode})
        except RedisError as exc:
            self._redis = None
            log_fe_error("scheduler", f"Redis write failed: {exc}", exc, instance=self._root_tag)
            return False
        return True

    def _write_targets(self) -> None:
        if not self._connect_redis():
            return
        assert self._redis is not None
        sink = self._sink_id()
        if not sink:
            return
        factories = [item["sink_id"] for item in connected_work_sinks(self._root_tag)]
        try:
            self._redis.hset(
                sched_wire.target_key(sink),
                mapping={"sinks": sched_wire.targets_json(factories)},
            )
        except RedisError as exc:
            self._redis = None
            log_fe_error("scheduler", f"Redis write failed: {exc}", exc, instance=self._root_tag)

    def _poll(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_poll) < POLL_INTERVAL_SEC:
            return
        self._last_poll = now
        if not self._connect_redis():
            self._jobs = []
            self._link_down = True
            self._refresh_widgets()
            return
        client = self._redis
        assert client is not None
        sink = self._sink_id()
        rows: list[JobRow] = []
        try:
            ids = sched_wire.parse_queue_ids(
                client.lrange(sched_wire.queue_key(sink), 0, -1) if sink else []
            )
            if not ids and sink:
                for fields in self._scan_jobs(client, sink):
                    order_id = fields.get("order_id") or ""
                    if order_id and order_id not in ids:
                        ids.append(order_id)
            for order_id in ids:
                raw = client.hgetall(sched_wire.job_key(order_id))
                if not raw:
                    continue
                try:
                    job = sched_wire.parse_job(raw)
                except ValueError:
                    continue
                rows.append(
                    JobRow(
                        order_id=job["order_id"],
                        title=job["title"] or "untitled",
                        status=job["status"],
                        after=job["after"],
                        outbound_id=job["outbound_id"],
                        issue=job["issue"],
                    )
                )
            self._link_down = False
            clear_fe_error("scheduler", instance=self._root_tag)
        except RedisError as exc:
            self._redis = None
            self._link_down = True
            log_fe_error("scheduler", f"Redis read failed: {exc}", exc, instance=self._root_tag)
        self._jobs = rows
        if self._selected and self._selected not in {row.order_id for row in rows}:
            self._selected = ""
        self._refresh_widgets()

    def _scan_jobs(self, client, sink: str) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for key in client.scan_iter(match=f"{sched_wire.SCHEDULEJOB_PREFIX}*", count=100):
            try:
                job = sched_wire.parse_job(client.hgetall(key))
            except ValueError:
                continue
            if job.get("sink_id") and job["sink_id"] != sink:
                continue
            out.append(job)
        return out

    def _refresh_widgets(self) -> None:
        well = self._tag("queue")
        if not dpg.does_item_exist(well):
            return
        children = list(dpg.get_item_children(well, 1) or ())
        for child in children:
            dpg.delete_item(child)
        shown = self._jobs[: self._max_depth] if self._max_depth else self._jobs
        visible = min(max(len(self._jobs), 1), self._max_depth)
        if dpg.does_item_exist(well):
            dpg.configure_item(well, height=layout.fitted_well_height(visible, self._zoom))
        now = time.monotonic()
        for row in shown:
            btn = self._tag(f"job_{row.order_id}")
            lamp_dl = self._tag(f"job_lamp_{row.order_id}")
            layout.list_row(
                well,
                self._tag(f"job_row_{row.order_id}"),
                [
                    (
                        "button",
                        layout.FLEX,
                        btn,
                        {
                            "label": _short(row.title),
                            "tooltip": _job_tip(
                                {
                                    "title": row.title,
                                    "status": row.status,
                                    "after": row.after,
                                }
                            ),
                            "callback": self._on_job,
                            "user_data": row.order_id,
                        },
                    ),
                    (
                        "lamp",
                        layout.LAMP,
                        lamp_dl,
                        {
                            "dot": self._tag(f"job_dot_{row.order_id}"),
                            "color": _job_color(row.status, now),
                            "tooltip": row.status,
                        },
                    ),
                ],
                scope=self._layout,
            )
        self._paint_lamps()

    def _paint_lamps(self) -> None:
        now = time.monotonic()
        if self._link_down:
            color = COLOR_ERR
            tip = "redis down"
        elif any(row.status == sched_wire.STATUS_FAILED for row in self._jobs):
            color = COLOR_ERR
            tip = "a job failed"
        elif any(row.status == sched_wire.STATUS_RUNNING for row in self._jobs):
            on = int(now / LAMP_BLINK_SEC) % 2 == 0
            color = COLOR_WAIT if on else MUTED
            tip = "releasing"
        elif any(row.status == sched_wire.STATUS_BLOCKED for row in self._jobs):
            color = COLOR_BLOCK
            tip = "waiting on a predecessor"
        elif self._jobs:
            color = COLOR_DIM
            tip = f"{len(self._jobs)} held"
        else:
            color = COLOR_DIM
            tip = "serial holds the next job · parallel forwards now"
        dot = self._tag("stat")
        if dpg.does_item_exist(dot):
            dpg.configure_item(dot, fill=color, color=color)
        self._set_tip(f"{self._tag('stat_dl')}::hover::tip", tip)
        for row in self._jobs:
            job_dot = self._tag(f"job_dot_{row.order_id}")
            if dpg.does_item_exist(job_dot):
                job_color = _job_color(row.status, now)
                dpg.configure_item(job_dot, fill=job_color, color=job_color)

    def _set_tip(self, tip: str, text: str) -> None:
        if not dpg.does_item_exist(tip):
            return
        for child in dpg.get_item_children(tip, 1) or ():
            dpg.set_value(child, text)
            return


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    SchedulerFE(parameters).build_ui(
        parent, tag_prefix=tag_prefix, width=width, height=height
    )


def read_parameters(tag_prefix: str) -> dict[str, str]:
    saved: dict[str, str] = {}
    mode_tag = f"{tag_prefix}::mode"
    if dpg.does_item_exist(mode_tag):
        saved[PARAM_MODE] = _chosen_mode(dpg.get_value(mode_tag) or "")
    depth_tag = f"{tag_prefix}::max_depth"
    if dpg.does_item_exist(depth_tag):
        saved[PARAM_MAX_DEPTH] = str(_clamp_depth(dpg.get_value(depth_tag)))
    return saved


def list_jobs(tag_prefix: str) -> list[dict[str, str]]:
    node = _LIVE.get(tag_prefix)
    if node is None:
        return []
    return node.list_jobs()


def set_mode(tag_prefix: str, mode: str) -> bool:
    node = _LIVE.get(tag_prefix)
    if node is None:
        return False
    return node.set_mode(mode)


def release_job(tag_prefix: str, job_id: str) -> bool:
    node = _LIVE.get(tag_prefix)
    if node is None:
        return False
    return node.release_job(job_id)


def remove_job(tag_prefix: str, job_id: str) -> bool:
    node = _LIVE.get(tag_prefix)
    if node is None:
        return False
    return node.remove_job(job_id)


def preview_fixtures(state: str) -> Optional[dict]:
    if state == "empty":
        return {}
    if state == "one":
        return {"parameters": {PARAM_MODE: sched_wire.MODE_SERIAL}}
    if state == "long":
        return {"parameters": {PARAM_MODE: sched_wire.MODE_PARALLEL, PARAM_MAX_DEPTH: "4"}}
    return None
