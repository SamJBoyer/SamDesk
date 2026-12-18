"""Who holds a GitHub issue or pull: claims derived from the factory registry.

A dispatcher must not send a second agent at work that is already in hand,
and must offer the work again once its agent failed. GitHub does not record
that; the factories' Redis registry does (WORK hashes, ``CLOUDRUN:*`` /
``REMOTERUN:*``, ``CLAUDECODERUN:*``, ``CLOUDQUEUE:*``, ``CLAUDECODEQUEUE:*``, ``CLOUDSETTLED:*``, ``CLOUDFINISHED``).
``issue_claims`` reads it for one repo. ``SessionOrders`` bridges the moment
between a click and the first record a factory writes.

IssueSelector uses it for issues and MergeResolver for pull numbers (a
merge-fix order carries the pull number as ``issue``). It runs on a worker
thread.
"""

from __future__ import annotations

import threading
import time
from typing import Iterable, Mapping, Optional

from samdesk_contracts.human_gate import parse_github_repo
from samdesk_contracts.wire import claude_code as claude_wire
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import claude_cloud as claude_cloud_wire
from samdesk_contracts.wire import remote as remote_wire
from samdesk_contracts.wire import work as work_wire

# What Redis says about a number. A number with neither is free.
CLAIMED = "claimed"
FAILED = "failed"
# CLOUDFINISHED entries read back when settling orders; newest first.
FINISHED_LOOKBACK = 500
# An order this process sent holds its number only while nothing else in Redis
# knows it: no run, no remote queue entry, no settled row, no stage holding it
# (``work_wire.HELD_BY_FIELD``, which has no time limit). If none of those
# appears inside this window the order never reached a factory (a dead stage,
# a factory that was not running), so the number is free again.
SESSION_CLAIM_TTL_SEC = 15 * 60
FAILURE_REASONS = {
    cloud_wire.STATUS_STARTUP_ERROR: "could not start",
    cloud_wire.STATUS_ERROR: "run failed",
}


class SessionOrders:
    """Order ids this process sent, each remembered for ``ttl`` seconds.

    ``sent`` maps an order id to ``time.monotonic()`` at send. Thread-safe.
    """

    def __init__(self, ttl: float = SESSION_CLAIM_TTL_SEC) -> None:
        self.ttl = float(ttl)
        self.sent: dict[str, float] = {}
        self._lock = threading.Lock()

    def remember(self, order_ids: Iterable[object]) -> None:
        now = time.monotonic()
        with self._lock:
            for order_id in order_ids:
                self.sent[str(order_id)] = now

    def live(self) -> set[str]:
        """Order ids still inside the window. Older ones are forgotten."""
        now = time.monotonic()
        with self._lock:
            for order_id, sent_at in list(self.sent.items()):
                if now - sent_at >= self.ttl:
                    del self.sent[order_id]
            return set(self.sent)


def order_target(fields: Mapping[str, str]) -> Optional[tuple[tuple[str, str], int]]:
    """``((owner, repo), number)`` a WORK or run hash names, else ``None``."""
    raw = str(fields.get("issue") or fields.get("ticket") or "").strip().lstrip("#")
    if not raw.isdigit():
        return None
    parsed = parse_github_repo(str(fields.get("repo_url") or ""))
    if parsed is None:
        slug = str(fields.get("repo") or "").strip()
        if slug.count("/") != 1:
            return None
        parsed = (slug.split("/")[0], slug.split("/")[1])
    return (parsed[0].lower(), parsed[1].lower()), int(raw)


def durable_outcomes(client, order_ids: Iterable[str]) -> dict[str, dict[str, str]]:
    """``CLOUDSETTLED`` rows for these orders. Empty when the hash was never written.

    A stream page is not the whole history. The hash is, and it carries ``seq``
    so two outcomes for one number still have an order after the stream trims.
    """
    ids = [order_id for order_id in order_ids if order_id]
    if not ids:
        return {}
    rows: list = []
    try:
        pipe = client.pipeline()
    except Exception:
        pipe = None
    if pipe is None:
        for order_id in ids:
            try:
                rows.append(client.hgetall(cloud_wire.cloudsettled_key(order_id)) or {})
            except Exception:
                rows.append({})
    else:
        for order_id in ids:
            pipe.hgetall(cloud_wire.cloudsettled_key(order_id))
        try:
            rows = list(pipe.execute())
        except Exception:
            return {}
    out: dict[str, dict[str, str]] = {}
    for order_id, raw in zip(ids, rows):
        if not raw:
            continue
        try:
            parsed = cloud_wire.parse_cloudfinished(raw)
        except ValueError:
            continue
        parsed["seq"] = str(raw.get("seq") or "")
        out[order_id] = parsed
    return out


def issue_claims(
    client,
    owner: str,
    repo: str,
    session_orders: set[str],
    *,
    handoff_holds: bool = True,
) -> dict[int, tuple[str, str]]:
    """Which numbers on ``owner/repo`` Redis says are taken, and which failed.

    ``{number: (CLAIMED, "")}`` has an order that is still live: a run on a
    VM, a run that has handed its pull request to GitHub, an order held for a
    remote machine, or an order this process just sent. ``{number: (FAILED,
    reason)}`` has a newest settled order that errored. A number whose newest
    order was cancelled, or that has no order at all, is absent: it is free.

    A WORK hash with no run and no outcome, that this process did not send, no
    remote machine is holding and no stage is holding for a WHEN, never started.
    It is not a claim. A held order stays claimed for as long as it is held.

    ``handoff_holds=False`` frees a number once its order handed a pull request
    to GitHub. MergeResolver passes it: a finished fix is done, and a pull that
    conflicts again needs a new agent.
    """
    wanted = (owner.lower(), repo.lower())
    targets: dict[str, int] = {}
    stage_held: dict[str, str] = {}
    for fields in work_wire.list_work(client):
        target = order_target(fields)
        order_id = str(fields.get("order_id") or "").strip()
        if target and target[0] == wanted and order_id:
            targets[order_id] = target[1]
            holder = str(fields.get(work_wire.HELD_BY_FIELD) or "").strip()
            if holder:
                stage_held[order_id] = holder
    alive: dict[str, bool] = {}

    def holder_alive(holder: str) -> bool:
        # A hold lasts as long as its holder: a live member hash, or the copy a
        # clean stop kept. A deleted member or graph, or an expired keep, frees it.
        if holder not in alive:
            try:
                alive[holder] = bool(client.exists(f"RUNNER:MEMBER:{holder}", f"RUNNER:KEPT:{holder}"))
            except Exception:
                alive[holder] = True  # cannot tell: keep the order claimed
        return alive[holder]

    # The settled row remembers its ticket (``publish_finished``), so a claim
    # outlives the WORK hash, which expires once the order is settled.
    settled_keys = list(client.scan_iter(match=f"{cloud_wire.CLOUDSETTLED_PREFIX}*", count=100))
    for key in settled_keys:
        fields = client.hgetall(key)
        target = order_target(fields)
        order_id = str(fields.get("order_id") or "").strip()
        if target and target[0] == wanted and order_id:
            targets.setdefault(order_id, target[1])

    runs: dict[str, dict[str, str]] = {}
    for prefix in (
        cloud_wire.CLOUDRUN_PREFIX,
        remote_wire.REMOTERUN_PREFIX,
        claude_cloud_wire.CLAUDECLOUDRUN_PREFIX,
        claude_wire.CLAUDECODERUN_PREFIX,
    ):
        for key in client.scan_iter(match=f"{prefix}*", count=100):
            fields = client.hgetall(key)
            try:
                run = cloud_wire.parse_cloudrun(fields)
            except ValueError:
                continue
            runs[run["order_id"]] = run
            target = order_target(run)
            if target and target[0] == wanted:
                targets.setdefault(run["order_id"], target[1])

    outcomes: dict[str, tuple[int, str]] = {}
    entries = client.xrevrange(cloud_wire.CLOUDFINISHED_STREAM, count=FINISHED_LOOKBACK)
    for rank, (_entry_id, fields) in enumerate(entries or []):
        try:
            parsed = cloud_wire.parse_cloudfinished(fields)
        except ValueError:
            continue
        outcomes.setdefault(parsed["order_id"], (rank, parsed["status"]))
    durable = durable_outcomes(client, targets)

    held: set[str] = set()
    for prefix in (remote_wire.CLOUDQUEUE_PREFIX, claude_wire.CLAUDECODEQUEUE_PREFIX):
        for key in client.scan_iter(match=f"{prefix}*", count=100):
            held.update(remote_wire.parse_queue_ids(client.lrange(key, 0, -1)))

    claimed: set[int] = set()
    newest: dict[int, tuple[int, str]] = {}
    for order_id, number in targets.items():
        run = runs.get(order_id)
        remembered = durable.get(order_id)
        if remembered and (
            remembered["pr_url"]
            or remembered["status"] == cloud_wire.STATUS_FINISHED
        ):
            # Handoff drops the live hash. The number stays taken.
            if handoff_holds:
                claimed.add(number)
            continue
        if run and (run["pr_url"] or run["status"] not in cloud_wire.TERMINAL_STATUSES):
            if handoff_holds or not run["pr_url"]:
                claimed.add(number)
            continue
        if remembered is not None:
            try:
                seq = int(remembered.get("seq") or "0")
            except ValueError:
                seq = 0
            # A hash outranks anything still inside the stream window.
            rank = -seq if seq else -(10**9)
            if number not in newest or rank < newest[number][0]:
                newest[number] = (rank, remembered["status"])
            continue
        settled = outcomes.get(order_id)
        if settled is not None:
            if number not in newest or settled[0] < newest[number][0]:
                newest[number] = settled
            continue
        held_here = order_id in stage_held and holder_alive(stage_held[order_id])
        if run is None and (order_id in session_orders or order_id in held or held_here):
            claimed.add(number)

    claims: dict[int, tuple[str, str]] = {}
    for number, (_rank, status) in newest.items():
        if status in FAILURE_REASONS:
            claims[number] = (FAILED, FAILURE_REASONS[status])
    for number in claimed:
        claims[number] = (CLAIMED, "")
    return claims
