"""The factory model base: what CursorCloudFactory and CursorRemoteFactory share.

Graph runners project (#492), wave 3 (#502). A factory member is two halves:

- its **back-end** (``CloudFactoryManager`` / ``CloudRemoteManager``) listens
  on ``WORK:<member_id>``, launches the agents, follows them to a pull
  request, links the pull to its issue (``Closes #N``) and records the
  outcome (``CLOUDRUN`` / ``REMOTERUN``, ``CLOUDSETTLED``, ``CLOUDFINISHED``).
  All the follow-up lives there; this module never does any of it.
- its **model** (this base, subclassed by ``cloud_factory_model`` and
  ``cloud_remote_model``) reads those same keys and holds the board: the
  queued, running and completed lists, what was dismissed, the well depth
  and, for the remote factory, the machine list and the target machine
  (``CLOUDTARGET:<member_id>``). It serves the public actions
  (``ABORT_CLOUD_AGENT``, ``REMOVE_QUEUED_ORDER``, ``DISMISS_COMPLETED_ORDER``
  and the lists).

The model is not an ``address_sink``: the back-end owns ``WORK:<member_id>``,
and a second subscriber would be counted by ``PUBLISH`` and hide a dead
back-end. It declares the back-end instead (``backends`` /
``backend_parameter_names``), so the graph runner ``ensure``s it with the
launch parameters the canvas sends in ``SUPERVISOR:LAUNCHREQUEST``.

The poll. On a runner the model polls itself: a timer every
:data:`POLL_INTERVAL_SEC` takes a snapshot on the loop, reads Redis on a worker
(``ctx.port.submit``) and applies the result on the loop. The developer
preview binding (a local copy, tests only) sets ``auto_poll = False`` and
``blocking_io = True``: its view calls :meth:`FactoryModel.poll_now` on the frame thread at its
own cadence, exactly as the board did before (``docs/bugs/
blocking_io_on_the_ui_thread.md``). An action that writes (an abort, a remove,
a machine choice) writes at once on the caller's thread (one ``HSET`` or
``XADD``, as a WORK dispatch does) and then polls.

Pure: no Dear PyGui, no samdesk package but contracts. The Redis exceptions
are imported for their types only; clients come from ``redis_connect``
(through :meth:`FactoryModel.io_name`).
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, ClassVar, Mapping, Optional

from redis.exceptions import RedisError

from samdesk_contracts.node_logging import clear_fe_error, log_fe_error
from samdesk_contracts.runner.board import (
    DEFAULT_DEPTH,
    MAX_DEPTH_LIMIT,
    PARAM_MAX_DEPTH,
    clamp_depth,
    depth_input,
)
from samdesk_contracts.runner.io_seam import HostIo
from samdesk_contracts.runner.model import ModelContext, NodeModel
from samdesk_contracts.supervisor_client import redis_connect  # noqa: F401 - an io_name default
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import remote as remote_wire
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.factory import (
    STATUS_CANCELLED,
    STATUS_ERROR,
    STATUS_FINISHED,
    STATUS_STARTUP_ERROR,
    TERMINAL_STATUSES,
    is_terminal,
)

__all__ = [
    "DEFAULT_DEPTH",
    "FactoryModel",
    "LIVE_STOPPING",
    "LIVE_STOPPING_WITH_PR",
    "late_runs_status",
    "LiveRow",
    "MAX_DEPTH_LIMIT",
    "OrderRow",
    "PARAM_MAX_DEPTH",
    "POLL_INTERVAL_SEC",
    "PollResult",
    "STATUS_UNDELIVERED",
    "clamp_depth",
    "depth_input",
    "lamp_tip",
]

POLL_INTERVAL_SEC = 1.5
WORK_RECENT = 12
FINISHED_RECENT = 12
# A queued row's status when nothing will ever launch it: no run, not on the
# back-end's ``CLOUDQUEUE`` line, and posted more than ``STALE_AFTER_SEC`` ago
# (an order sent while the factory was down, or one the back-end refused). It is
# not ``starting``, and REMOVE_QUEUED_ORDER settles it as cancelled.
STATUS_UNDELIVERED = "undelivered"
STALE_AFTER_SEC = 90.0
HASH_SCAN_COUNT = 100
# The canvas copy's connect, as the board's: fail fast on the frame thread.
CONNECT_TIMEOUT_SEC = 1.5
SOCKET_TIMEOUT_SEC = 2.0


FAILURES = frozenset({STATUS_ERROR, STATUS_CANCELLED, STATUS_STARTUP_ERROR})
BAD = frozenset({STATUS_ERROR, STATUS_STARTUP_ERROR})

_CONNECT_ERRORS = (RedisError, OSError, ValueError)


@dataclass
class OrderRow:
    order_id: str
    title: str
    status: str
    pr_url: str = ""
    issue: str = ""


@dataclass
class LiveRow:
    agent_id: str
    order_id: str
    title: str
    status: str


# What the running column says while an agent that reached its handoff is being
# stopped (the back-end marks the live hash ``cancel_pending`` with a ``settle``
# kind). The order is not finished until the stop is confirmed.
LIVE_STOPPING_WITH_PR = "PR open \u00b7 stopping agent"
LIVE_STOPPING = "finished \u00b7 stopping agent"


def late_runs_status(count: int) -> str:
    """The completed-row status of a finished order whose agent started late runs."""
    return f"finished \u00b7 {count} late run(s) cancelled"


def _stopping_label(raw: Mapping[str, Any], status: str) -> str:
    """The running-column status for an agent whose stop is not confirmed yet, else ``""``."""
    if is_terminal(status) or not str(raw.get("cancel_pending") or "").strip():
        return ""
    settle = str(raw.get("settle") or "").strip()
    if settle in {cloud_wire.SETTLE_HANDOFF, cloud_wire.SETTLE_FIX_URL}:
        return LIVE_STOPPING_WITH_PR
    if settle == cloud_wire.SETTLE_FIX_DONE:
        return LIVE_STOPPING
    return ""


def lamp_tip(kind: str, status: str) -> str:
    """The word a ticket's lamp tooltip shows, by column (``queue``, ``live``, ``complete``)."""
    if kind == "complete":
        if status == STATUS_FINISHED:
            return "finished"
        if status in BAD:
            return "failed"
        if status == STATUS_CANCELLED:
            return "cancelled"
        return status or "complete"
    if kind != "queue":
        return status or "running"
    if status in BAD:
        return "died"
    if status == STATUS_CANCELLED:
        return "cancelled"
    if status == STATUS_UNDELIVERED:
        return "undelivered"
    if not status:
        return "in progress"
    return "ready"


def _order_dict(row: OrderRow) -> dict[str, str]:
    return {
        "order_id": row.order_id,
        "title": row.title,
        "status": row.status,
        "pr_url": row.pr_url,
        "issue": row.issue,
    }


def _live_dict(row: LiveRow) -> dict[str, str]:
    return {
        "agent_id": row.agent_id,
        "order_id": row.order_id,
        "title": row.title,
        "status": row.status,
    }


def _orders_from(raw: Any) -> list[OrderRow]:
    out: list[OrderRow] = []
    for item in raw if isinstance(raw, list) else ():
        if isinstance(item, Mapping) and str(item.get("order_id") or ""):
            out.append(
                OrderRow(
                    str(item.get("order_id") or ""),
                    str(item.get("title") or ""),
                    str(item.get("status") or ""),
                    str(item.get("pr_url") or ""),
                    str(item.get("issue") or ""),
                )
            )
    return out


def _live_from(raw: Any) -> list[LiveRow]:
    out: list[LiveRow] = []
    for item in raw if isinstance(raw, list) else ():
        if isinstance(item, Mapping) and str(item.get("agent_id") or ""):
            out.append(
                LiveRow(
                    str(item.get("agent_id") or ""),
                    str(item.get("order_id") or ""),
                    str(item.get("title") or ""),
                    str(item.get("status") or ""),
                )
            )
    return out


@dataclass
class PollSnapshot:
    """What one poll needs, read on the loop."""

    client: Any
    redis_url: str
    member_id: str
    # The machine to re-assert on ``CLOUDTARGET`` (remote factory), ``""`` for none.
    target: str = ""


@dataclass
class PollResult:
    """What one poll read. Built on a worker (or the canvas frame), applied on the loop."""

    client: Any = None
    # Connect failed: the rows are cleared.
    down: str = ""
    # A read failed after the connect: the rows are kept.
    read_error: str = ""
    exc: Optional[BaseException] = None
    orders: list[OrderRow] = field(default_factory=list)
    completed: list[OrderRow] = field(default_factory=list)
    live: list[LiveRow] = field(default_factory=list)
    has_error: bool = False
    # Subclass findings (the remote factory: machines, target write).
    extra: dict[str, Any] = field(default_factory=dict)


class FactoryModel(HostIo, NodeModel):
    """A factory board: queued, running and completed orders, read from Redis.

    Subclasses set ``node_name``, ``pins``, ``parameter_names``, ``actions``,
    ``backends`` / ``backend_parameter_names`` and :attr:`wire` (the
    ``samdesk_contracts.wire`` module whose ``CLOUDRUN_PREFIX`` /
    ``parse_cloudrun`` name their live registry).
    """

    wire: ClassVar[Any] = cloud_wire
    inputs = (depth_input("cloud_factory_frontend.app"),)

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self.redis_url = str(ctx.redis_url or "")
        self._redis: Any = None
        self.orders: list[OrderRow] = []
        self.live: list[LiveRow] = []
        self.completed: list[OrderRow] = []
        self.held_completed: list[OrderRow] = []
        # Dismiss hides a ticket for this board only. The settlement hash stays,
        # so a new board (or a restarted runner without this state) shows it again.
        self.dismissed: set[str] = set()
        self.has_error = False
        self.link_down = False
        self.starting = False
        self.fault = ""
        self.polls = 0
        self.max_depth = clamp_depth(self._parameters.get(PARAM_MAX_DEPTH, "") or DEFAULT_DEPTH)
        if PARAM_MAX_DEPTH in self.parameter_names:
            self._parameters[PARAM_MAX_DEPTH] = str(self.max_depth)
        # The canvas host flips these two (see the module docstring).
        self.auto_poll = True
        self.blocking_io = False
        # ``(text, exc)`` for a failure; the canvas view logs it under its tag.
        self.report: Optional[Callable[[str, Optional[BaseException]], None]] = None
        self._started = False
        self._inflight = False
        self._again = False
        self._timer: Any = None

    # --- I/O --------------------------------------------------------------------

    def io_name(self, name: str) -> Any:
        """A helper by name: on ``io`` (the canvas view module), the model's module, then here."""
        for source in (self.io, sys.modules.get(type(self).__module__)):
            found = getattr(source, name, None) if source is not None else None
            if found is not None:
                return found
        return globals()[name]

    def poll_interval(self) -> float:
        try:
            return max(0.05, float(self.io_name("POLL_INTERVAL_SEC")))
        except (KeyError, TypeError, ValueError):
            return POLL_INTERVAL_SEC

    def _connect(self, url: str) -> Any:
        """A pinged client for ``url``. Raises when Redis cannot be reached."""
        client = self.io_name("redis_connect")(
            url or None,
            socket_connect_timeout=CONNECT_TIMEOUT_SEC,
            socket_timeout=SOCKET_TIMEOUT_SEC,
        )
        client.ping()
        return client

    def _live_client(self, client: Any, url: str) -> tuple[Any, str, Optional[BaseException]]:
        """``client`` if it still answers, else a new one: ``(client, error, exc)``."""
        if client is not None:
            try:
                client.ping()
                return client, "", None
            except _CONNECT_ERRORS:
                client = None
        try:
            return self._connect(url), "", None
        except _CONNECT_ERRORS as exc:
            return None, f"Redis unavailable: {exc}", exc

    def _report(self, text: str, exc: Optional[BaseException] = None) -> None:
        if self.report is not None:
            self.report(text, exc)
            return
        log_fe_error(self.node_name, text, exc, instance=self.ctx.member_id)

    def _drop_client(self) -> None:
        client, self._redis = self._redis, None
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 - closing is best effort
                pass

    # --- state ------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        return {
            "queued": [_order_dict(row) for row in self.orders],
            "running": [_live_dict(row) for row in self.live],
            "completed": [_order_dict(row) for row in self.completed],
            "dismissed": sorted(self.dismissed),
            "max_depth": self.max_depth,
            "has_error": self.has_error,
            "link_down": self.link_down,
            "starting": self.starting,
            "fault": self.fault,
        }

    def restore(self, state: Mapping[str, Any]) -> None:
        self.orders = _orders_from(state.get("queued"))
        self.live = _live_from(state.get("running"))
        self.completed = _orders_from(state.get("completed"))
        self.held_completed = list(self.completed)
        dismissed = state.get("dismissed")
        self.dismissed = (
            {str(item) for item in dismissed if str(item)} if isinstance(dismissed, list) else set()
        )
        self.has_error = bool(state.get("has_error"))
        self.link_down = bool(state.get("link_down"))
        self.starting = bool(state.get("starting"))
        self.fault = str(state.get("fault") or "")

    # --- lifecycle --------------------------------------------------------------

    def start(self) -> None:
        self._started = True
        if self.auto_poll:
            self._timer = self.ctx.port.call_later(0.0, self._tick_poll)

    def stop(self) -> None:
        self._started = False
        self._again = False
        timer, self._timer = self._timer, None
        cancel = getattr(timer, "cancel", None)
        if callable(cancel):
            cancel()
        self._drop_client()

    def on_parameters(self, changed: Mapping[str, str]) -> None:
        if PARAM_MAX_DEPTH in changed:
            self.max_depth = clamp_depth(changed[PARAM_MAX_DEPTH])
            self._parameters[PARAM_MAX_DEPTH] = str(self.max_depth)

    # --- the poll ---------------------------------------------------------------

    def _tick_poll(self) -> None:
        if not self._started:
            return
        self.request_poll()
        self._timer = self.ctx.port.call_later(self.poll_interval(), self._tick_poll)

    def request_poll(self) -> None:
        """Read the board again: now on this thread (canvas copy), else on a worker."""
        if self.blocking_io:
            self.poll_now()
            return
        if self._inflight:
            self._again = True
            return
        snapshot = self._snapshot()
        self._inflight = True
        self.ctx.port.submit(
            lambda: self._fetch(snapshot), on_done=self._landed, on_error=self._crashed
        )

    def poll_now(self) -> None:
        """One poll, start to finish, on the calling thread (the canvas frame, a test)."""
        self._apply_poll(self._fetch(self._snapshot()))

    def _landed(self, result: PollResult) -> None:
        self._inflight = False
        self._apply_poll(result)
        if self._again and self._started:
            self._again = False
            self.request_poll()

    def _crashed(self, exc: BaseException) -> None:
        self._inflight = False
        self._redis = None
        self.has_error = True
        self.link_down = True
        self.fault = f"Poll failed: {exc}"
        self._report(self.fault, exc)
        self.changed()

    def _snapshot(self) -> PollSnapshot:
        return PollSnapshot(
            client=self._redis,
            redis_url=self.redis_url,
            member_id=str(self.ctx.member_id or ""),
            target=self._target_to_assert(),
        )

    def _target_to_assert(self) -> str:
        """Hook: the machine to re-assert on each poll (remote factory)."""
        return ""

    def _fetch(self, snap: PollSnapshot) -> PollResult:
        """The Redis reads of one poll. Touches nothing on ``self`` but helpers and ``wire``."""
        client, down, exc = self._live_client(snap.client, snap.redis_url)
        if client is None:
            return PollResult(client=None, down=down, exc=exc)
        result = PollResult(client=client)
        try:
            self._read_board(client, snap.member_id, result)
        except RedisError as read_exc:
            result.client = None
            result.read_error = f"Redis read failed: {read_exc}"
            result.exc = read_exc
            return result
        self._fetch_more(client, snap, result)
        return result

    def _fetch_more(self, client: Any, snap: PollSnapshot, result: PollResult) -> None:
        """Hook: subclass reads after the board (the remote factory's machines and target)."""

    def _read_board(self, client: Any, member_id: str, result: PollResult) -> None:
        runs = self._scan_runs(client)
        finished = self._finished_by_order(client)
        handed_off = {
            run["order_id"]: run["pr_url"]
            for run in runs.values()
            if run["pr_url"] and run["status"] not in FAILURES
        }
        live_by_order = {
            run["order_id"]: run
            for run in runs.values()
            if not is_terminal(run["status"])
            and not run["pr_url"]
            and (finished.get(run["order_id"]) or {}).get("status") not in TERMINAL_STATUSES
        }
        queued, completed = self._split_orders(
            client, member_id, live_by_order, finished, handed_off
        )
        result.orders = self._order_queue(client, member_id, queued)
        late = self._late_runs(client)
        for row in completed:
            count = late.get(row.order_id, 0)
            if count and row.status == STATUS_FINISHED:
                row.status = late_runs_status(count)
        result.completed = completed
        result.live = self._live_from_runs(runs, finished)
        result.has_error = any(done.get("status") in BAD for done in finished.values()) or any(
            run.get("status") in BAD for run in runs.values()
        )

    def _late_runs(self, client: Any) -> dict[str, int]:
        """Runs a handed-off agent started after its order was reported finished.

        The back-end counts them on ``<run prefix>WATCH:<agent_id>`` while it
        watches the stopped agent (``relapses``). Returns order id to count.
        """
        prefix = f"{self.wire.CLOUDRUN_PREFIX.rstrip(':')}WATCH:"
        late: dict[str, int] = {}
        try:
            for key in client.scan_iter(match=f"{prefix}*", count=HASH_SCAN_COUNT):
                fields = client.hgetall(key)
                try:
                    count = int(fields.get("relapses") or 0)
                except ValueError:
                    continue
                order_id = str(fields.get("order_id") or "").strip()
                if order_id and count > 0:
                    late[order_id] = count
        except RedisError:
            return {}
        return late

    def _order_queue(self, client: Any, member_id: str, rows: list[OrderRow]) -> list[OrderRow]:
        """Hook: the queued rows in the order the back-end holds them (remote factory)."""
        return rows

    def _scan_runs(self, client: Any) -> dict[str, dict[str, str]]:
        runs: dict[str, dict[str, str]] = {}
        for key in client.scan_iter(match=f"{self.wire.CLOUDRUN_PREFIX}*", count=HASH_SCAN_COUNT):
            try:
                agent_id = self.wire.agent_id_from_key(key)
                raw = client.hgetall(key)
                parsed = self.wire.parse_cloudrun(raw)
            except ValueError:
                continue
            parsed["stopping"] = _stopping_label(raw, parsed["status"])
            runs[agent_id] = parsed
        return runs

    def _finished_by_order(self, client: Any) -> dict[str, dict[str, str]]:
        entries = client.xrevrange(self.wire.CLOUDFINISHED_STREAM, count=FINISHED_RECENT)
        by_order: dict[str, dict[str, str]] = {}
        for _entry_id, fields in entries:
            try:
                parsed = self.wire.parse_cloudfinished(fields)
            except ValueError:
                continue
            by_order.setdefault(parsed["order_id"], parsed)
        return by_order

    def _split_orders(
        self,
        client: Any,
        member_id: str,
        live_by_order: dict[str, dict[str, str]],
        finished_by_order: dict[str, dict[str, str]],
        handed_off: dict[str, str],
    ) -> tuple[list[OrderRow], list[OrderRow]]:
        """Waiting orders, and orders that finished, failed, or were cancelled.

        A pull URL or a terminal status means the order is done and lands on
        the complete column.
        """
        # ``list_work(input_id=...)`` already includes hashes with no owner.
        # Newest first, by the time each order was posted, so the recent cut
        # below keeps the newest settled orders and not whatever SCAN met first.
        hashes = sorted(
            work_wire.list_work(client, input_id=member_id),
            key=lambda fields: (
                work_wire.created_at(fields),
                str(fields.get("order_id") or ""),
            ),
            reverse=True,
        )
        outcomes = self._remembered_outcomes(
            client, [str(fields.get("order_id") or "") for fields in hashes]
        )
        held = self._held_ids(client, member_id)
        now = time.time()

        def stale(fields: Mapping[str, Any], order_id: str) -> bool:
            """Unsettled, unheld and old: no back-end will ever pick it up."""
            posted = work_wire.created_at(fields)
            return bool(posted) and order_id not in held and now - posted > STALE_AFTER_SEC

        queued: list[OrderRow] = []
        completed: list[OrderRow] = []
        for fields in hashes:
            try:
                parsed = work_wire.cloud_order_from_work(fields)
            except ValueError:
                order_id = str(fields.get("order_id") or "")
                done = outcomes.get(order_id) or {}
                row = OrderRow(order_id, "untitled", str(done.get("status") or ""))
                if not row.status and stale(fields, order_id):
                    row.status = STATUS_UNDELIVERED
                (completed if row.status in TERMINAL_STATUSES else queued).append(row)
                continue
            order_id = parsed["order_id"]
            if live_by_order.get(order_id):
                continue
            # The stream window is short and shared. The hash is the outcome
            # that remains after that window, including a handoff (PR URL,
            # no stream entry).
            done = outcomes.get(order_id) or (finished_by_order.get(order_id) or {})
            status = str(done.get("status") or "")
            pr_url = str(done.get("pr_url") or "") or handed_off.get(order_id, "")
            success = order_id in handed_off or (bool(pr_url) and status not in FAILURES)
            if success and status not in TERMINAL_STATUSES:
                status = STATUS_FINISHED
            row = OrderRow(
                order_id=order_id,
                title=parsed["title"],
                status=status,
                pr_url=pr_url,
                issue=str(parsed.get("issue") or ""),
            )
            if status in TERMINAL_STATUSES or success:
                completed.append(row)
                continue
            if not status and stale(fields, order_id):
                row.status = STATUS_UNDELIVERED
            queued.append(row)
        # Only settled orders count toward the recent limit. An order that has
        # not settled is never cut, however many settled ones are newer.
        return queued, completed[:WORK_RECENT]

    def _held_ids(self, client: Any, member_id: str) -> set[str]:
        """Order ids on this member's ``CLOUDQUEUE`` line (empty when unreadable)."""
        if not member_id:
            return set()
        try:
            return set(
                remote_wire.parse_queue_ids(client.lrange(remote_wire.cloudqueue_key(member_id), 0, -1))
            )
        except RedisError:
            return set()

    def _remembered_outcomes(self, client: Any, order_ids: list[str]) -> dict[str, dict[str, str]]:
        """``CLOUDSETTLED`` for each order that has one, in one round trip."""
        ids = [order_id for order_id in dict.fromkeys(order_ids) if order_id]
        if not ids:
            return {}
        try:
            pipe = client.pipeline()
            for order_id in ids:
                pipe.hgetall(self.wire.cloudsettled_key(order_id))
            rows = list(pipe.execute())
        except RedisError:
            return {}
        out: dict[str, dict[str, str]] = {}
        for order_id, raw in zip(ids, rows):
            if not raw:
                continue
            try:
                out[order_id] = self.wire.parse_cloudfinished(raw)
            except ValueError:
                continue
        return out

    def _live_from_runs(
        self,
        runs: dict[str, dict[str, str]],
        finished_by_order: dict[str, dict[str, str]],
    ) -> list[LiveRow]:
        rows: list[LiveRow] = []
        for agent_id, run in runs.items():
            status = run["status"]
            done = finished_by_order.get(run["order_id"]) or {}
            if is_terminal(status) or run["pr_url"]:
                continue
            if done.get("status") in TERMINAL_STATUSES:
                continue
            # An agent that reached its handoff stays running until it is
            # confirmed stopped, and says so.
            rows.append(
                LiveRow(agent_id, run["order_id"], run["title"], run.get("stopping") or status)
            )
        rows.sort(key=lambda r: (r.status, r.agent_id))
        return rows

    def _apply_poll(self, result: PollResult) -> None:
        """A poll's result, on the loop (or the canvas frame)."""
        self.polls += 1
        self._redis = result.client
        before = self.state()
        faults: list[tuple[str, Optional[BaseException]]] = []
        if result.down:
            self.orders = []
            self.live = []
            self.completed = []
            self.held_completed = []
            self.has_error = True
            self.link_down = True
            self.starting = False
            faults.append((result.down, result.exc))
        elif result.read_error:
            self.has_error = True
            self.link_down = True
            self.starting = any(not row.status for row in self.orders)
            faults.append((result.read_error, result.exc))
        else:
            self.orders = list(result.orders)
            self.held_completed = list(result.completed)
            self.completed = [
                row for row in self.held_completed if row.order_id not in self.dismissed
            ]
            self.live = list(result.live)
            self.has_error = bool(result.has_error)
            self.starting = any(not row.status for row in self.orders)
            self.link_down = False
        self._apply_more(result, faults)
        self.fault = faults[-1][0] if faults else ""
        for text, exc in faults:
            self._report(text, exc)
        if not faults and self.report is None:
            # Re-arm the log for the next failure (the canvas view clears its own).
            clear_fe_error(self.node_name, instance=self.ctx.member_id)
        # ``changed`` publishes a full member snapshot. A poll that read what
        # the board already shows (every 1.5 s, most of the time) sends nothing.
        if self.state() != before:
            self.changed()

    def _apply_more(
        self, result: PollResult, faults: list[tuple[str, Optional[BaseException]]]
    ) -> None:
        """Hook: apply a subclass's findings (``result.extra``)."""

    def _after_write(self) -> None:
        """An action wrote to Redis: read the board again."""
        if self.blocking_io:
            self.poll_now()
        elif self._started:
            self.request_poll()
        else:
            self.changed()

    def _client_now(self) -> Any:
        """A client that answers, for a write on the caller's thread, or ``None``."""
        client, down, exc = self._live_client(self._redis, self.redis_url)
        self._redis = client
        if client is None:
            self.link_down = True
            self.fault = down
            self._report(down, exc)
            self.changed()
        return client

    # --- actions ----------------------------------------------------------------

    def list_queued_orders(self) -> list[dict[str, str]]:
        return [_order_dict(row) for row in self.orders]

    def list_running_cloud_agents(self) -> list[dict[str, str]]:
        return [_live_dict(row) for row in self.live]

    def list_completed_orders(self) -> list[dict[str, str]]:
        return [_order_dict(row) for row in self.completed]

    def dismiss_completed_order(self, order_id: str) -> bool:
        """Drop one completed ticket from this board. The settlement record stays."""
        order_id = str(order_id or "").strip()
        if not order_id or all(row.order_id != order_id for row in self.completed):
            return False
        self.dismissed.add(order_id)
        self.completed = [row for row in self.completed if row.order_id != order_id]
        self.changed()
        return True

    def remove_queued_order(self, order_id: str) -> bool:
        order_id = str(order_id or "").strip()
        row = next((item for item in self.orders if item.order_id == order_id), None)
        if row is None or not order_id or row.status in TERMINAL_STATUSES:
            return False
        agent_id = next((live.agent_id for live in self.live if live.order_id == order_id), "")
        return self._cancel(order_id, agent_id)

    def abort_cloud_agent(self, agent_id: str) -> bool:
        agent_id = str(agent_id or "").strip()
        row = next((item for item in self.live if item.agent_id == agent_id), None)
        if row is None:
            return False
        return self._cancel(row.order_id, agent_id, STATUS_ERROR)

    def _cancel(self, order_id: str, agent_id: str = "", status: str = "") -> bool:
        """Write ``CLOUDFINISHED`` (cancelled, or error for an abort). The back-end stops the run."""
        client = self._client_now()
        if client is None:
            return False
        try:
            self.wire.publish_finished(
                client,
                self.wire.cloudfinished_fields(
                    order_id=order_id,
                    status=status or STATUS_CANCELLED,
                    agent_id=agent_id,
                ),
            )
        except RedisError as exc:
            self._redis = None
            self.has_error = True
            self.link_down = True
            self.fault = f"Redis publish failed: {exc}"
            self._report(self.fault, exc)
            self.changed()
            return False
        self._after_write()
        return True

    def set_max_depth(self, depth: int) -> int:
        """View input: the rows each well reserves (``MAX_DEPTH``)."""
        value = clamp_depth(depth)
        if value != self.max_depth or self._parameters.get(PARAM_MAX_DEPTH) != str(value):
            self.max_depth = value
            if PARAM_MAX_DEPTH in self.parameter_names:
                self._parameters[PARAM_MAX_DEPTH] = str(value)
            self.changed()
        return value
