"""The factory board's WORK list, held orders across a restart, and quiet polls (#552).

Headless and self-contained: an in-memory Redis (hashes, lists, a stream, expiry,
pipelines) and a scripted runtime stand in for the bus and for Cursor, so these
run with no server. Nothing here launches a paid agent: ``ScriptedRuntime`` only
counts ``launch`` calls, and the duplicate-launch tests assert that count.
"""

from __future__ import annotations

import json
import random
import time
from types import SimpleNamespace
from typing import Any, Optional

import pytest
from samdesk_contracts import AgentStartupError
from samdesk_contracts.runner.factory import WORK_RECENT
from samdesk_contracts.runner.model import ModelContext
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import remote as remote_wire
from samdesk_contracts.wire import work as work_wire

from cloud_factory_model import CursorCloudFactoryModel
from CloudFactoryManager.manager import CloudFactoryManager
from CloudRemoteManager.manager import CloudRemoteManager

REPO = "https://github.com/acme/widgets"
INPUT = "fac"


class MemoryRedis:
    """Enough of redis-py (``decode_responses=True``) for the board and the managers."""

    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.lists: dict[str, list[str]] = {}
        self.counters: dict[str, int] = {}
        self.streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self.expiry: dict[str, int] = {}
        self.listeners = 1
        self.shuffle = random.Random(552)
        self.rpushes = 0

    def ping(self) -> bool:
        return True

    def close(self) -> None:
        pass

    def publish(self, _channel: str, _message: Any) -> int:
        return self.listeners

    # hashes
    def hset(self, key: str, field: Any = None, value: Any = None, mapping: Optional[dict] = None) -> int:
        row = self.hashes.setdefault(key, {})
        items = dict(mapping or {})
        if field is not None:
            items[field] = value
        for name, item in items.items():
            row[str(name)] = "" if item is None else str(item)
        return len(items)

    def hget(self, key: str, field: str) -> Optional[str]:
        return self.hashes.get(key, {}).get(field)

    def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    def hdel(self, key: str, *fields: str) -> int:
        row = self.hashes.get(key, {})
        return sum(1 for name in fields if row.pop(name, None) is not None)

    def exists(self, key: str) -> int:
        return int(key in self.hashes or key in self.lists)

    def delete(self, *keys: str) -> int:
        count = 0
        for key in keys:
            count += int(self.hashes.pop(key, None) is not None) + int(self.lists.pop(key, None) is not None)
            self.expiry.pop(key, None)
        return count

    def expire(self, key: str, seconds: int) -> bool:
        if key not in self.hashes and key not in self.lists:
            return False
        self.expiry[key] = int(seconds)
        return True

    def ttl(self, key: str) -> int:
        if key not in self.hashes and key not in self.lists:
            return -2
        return self.expiry.get(key, -1)

    def scan_iter(self, match: str = "*", count: int = 10):
        prefix = match.rstrip("*")
        keys = [key for key in list(self.hashes) + list(self.lists) if key.startswith(prefix)]
        # Not insertion order and not creation order: SCAN promises neither.
        self.shuffle.shuffle(keys)
        yield from keys

    def incr(self, key: str) -> int:
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]

    # lists
    def rpush(self, key: str, *values: str) -> int:
        self.rpushes += 1
        self.lists.setdefault(key, []).extend(str(value) for value in values)
        return len(self.lists[key])

    def lrange(self, key: str, start: int, end: int) -> list[str]:
        items = self.lists.get(key, [])
        return list(items[start:] if end == -1 else items[start : end + 1])

    # streams
    def xadd(self, key: str, fields: dict, maxlen: Any = None, approximate: bool = True) -> str:
        entries = self.streams.setdefault(key, [])
        entry_id = f"{len(entries) + 1}-0"
        entries.append((entry_id, {str(k): str(v) for k, v in fields.items()}))
        return entry_id

    def xrevrange(self, key: str, max: str = "+", min: str = "-", count: Optional[int] = None):
        entries = list(reversed(self.streams.get(key, [])))
        if max.startswith("("):
            cut = int(max[1:].split("-")[0])
            entries = [e for e in entries if int(e[0].split("-")[0]) < cut]
        return entries[:count] if count else entries

    def xrange(self, key: str):
        return list(self.streams.get(key, []))

    def pipeline(self) -> "MemoryPipeline":
        return MemoryPipeline(self)


class MemoryPipeline:
    def __init__(self, redis: MemoryRedis) -> None:
        self.redis = redis
        self.calls: list[tuple[str, tuple, dict]] = []

    def __getattr__(self, name: str):
        def record(*args: Any, **kwargs: Any) -> "MemoryPipeline":
            self.calls.append((name, args, kwargs))
            return self

        return record

    def execute(self) -> list[Any]:
        return [getattr(self.redis, name)(*args, **kwargs) for name, args, kwargs in self.calls]


class ScriptedRuntime:
    """Counts launches. ``fail_first`` raises a retryable startup error that many times."""

    def __init__(self, fail_first: int = 0) -> None:
        self.fail_first = fail_first
        self.launches: list[str] = []
        self.cancelled: list[str] = []

    def launch(self, order: dict) -> Any:
        if self.fail_first > 0:
            self.fail_first -= 1
            raise AgentStartupError("rate limited", retryable=True)
        self.launches.append(order["order_id"])
        return SimpleNamespace(run_key=f"bc-{len(self.launches):03d}", run_id=f"run{len(self.launches)}")

    def poll(self, _run_key: str) -> Any:
        return SimpleNamespace(status="running", result="")

    def cancel(self, run_key: str) -> list[str]:
        self.cancelled.append(run_key)
        return []


class Inbox:
    """Stands in for the pub/sub inbox: refs queued by ``publish``, drained once."""

    def __init__(self) -> None:
        self.refs: list[dict[str, str]] = []

    def listen(self) -> None:
        pass

    def drain(self, *, timeout: float = 0.0) -> list[dict[str, str]]:
        out, self.refs = self.refs, []
        return out

    def close(self) -> None:
        pass


def post(
    redis: MemoryRedis,
    inbox: Optional[Inbox] = None,
    *,
    input_id: str = INPUT,
    title: str = "ticket",
    issue: str = "",
) -> str:
    """An order exactly as a sender posts it, and (with an inbox) its wake-up."""
    order_id = work_wire.dispatch_work(
        redis,
        input_id,
        {"repo_url": REPO, "title": title, "instructions": "Fix it.", "issue": issue},
    )
    if inbox is not None:
        inbox.refs.append(work_wire.work_ref_fields(key=work_wire.work_key(order_id)))
    return order_id


def settle(redis: MemoryRedis, order_id: str, status: str = cloud_wire.STATUS_FINISHED, **extra: str) -> None:
    cloud_wire.publish_finished(
        redis,
        cloud_wire.cloudfinished_fields(order_id=order_id, status=status, agent_id="bc-x", **extra),
        stream=False,
    )


def manager_for(cls, redis: MemoryRedis, runtime: ScriptedRuntime, inbox: Inbox, **kwargs: Any):
    manager = cls(
        redis=redis,
        runtime=runtime,
        input_id=INPUT,
        run_poll_interval=0.0,
        retry_delay=kwargs.pop("retry_delay", 0.0),
        **kwargs,
    )
    manager._inbox = inbox
    return manager


class Port:
    def __init__(self) -> None:
        self.changes = 0

    def changed(self) -> None:
        self.changes += 1


def board(redis: MemoryRedis, member: str = INPUT) -> tuple[CursorCloudFactoryModel, Port]:
    port = Port()
    model = CursorCloudFactoryModel(ModelContext(graph="g", member_id=member, port=port))  # type: ignore[arg-type]
    model.report = lambda text, exc: None
    model._redis = redis
    return model, port


# --- the board's WORK list ------------------------------------------------------


def test_dispatch_stamps_the_time_it_was_posted() -> None:
    redis = MemoryRedis()
    before = time.time()
    order = post(redis)
    fields = redis.hgetall(work_wire.work_key(order))
    assert before - 1 <= work_wire.created_at(fields) <= time.time() + 1
    # An order forwarded keeps its first stamp, and an old hash reads as the oldest.
    kept = work_wire.dispatch_work(redis, "other", {**fields, "created": "12.5"})
    assert work_wire.created_at(redis.hgetall(work_wire.work_key(kept))) == 12.5
    assert work_wire.created_at({"order_id": "legacy"}) == 0.0
    assert work_wire.created_at({"created": "garbage"}) == 0.0


def _seed_many(redis: MemoryRedis, settled: int) -> list[str]:
    """``settled`` finished orders, oldest first, spaced a second apart."""
    ids = []
    for n in range(settled):
        order = post(redis, title=f"done {n}")
        redis.hset(work_wire.work_key(order), mapping={"created": f"{1000 + n}.000"})
        settle(redis, order, pr_url=f"{REPO}/pull/{n}")
        ids.append(order)
    return ids


def test_a_new_order_is_listed_and_removable_after_many_settled_ones() -> None:
    redis = MemoryRedis()
    _seed_many(redis, 30)
    fresh = [post(redis, title=f"brand new {n}") for n in range(5)]  # newer than all of them
    newest = fresh[-1]
    model, _port = board(redis)

    model.poll_now()

    assert {row.order_id for row in model.orders} == set(fresh)
    assert model.remove_queued_order(newest) is True
    (cancelled,) = [f for _i, f in redis.xrange(cloud_wire.CLOUDFINISHED_STREAM) if f["order_id"] == newest]
    assert cancelled["status"] == cloud_wire.STATUS_CANCELLED


def test_the_completed_column_is_the_newest_settled_orders() -> None:
    redis = MemoryRedis()
    ids = _seed_many(redis, 30)
    model, _port = board(redis)

    model.poll_now()

    assert [row.order_id for row in model.completed] == list(reversed(ids))[:WORK_RECENT]
    assert [row.title for row in model.completed][0] == "done 29"


def test_an_unsettled_order_is_never_cut_however_old_it_is() -> None:
    redis = MemoryRedis()
    old = post(redis, title="waiting since forever")
    redis.hset(work_wire.work_key(old), mapping={"created": "1.000"})
    legacy = post(redis, title="written before created existed")
    redis.hdel(work_wire.work_key(legacy), "created")
    _seed_many(redis, 40)
    newer_queued = [post(redis, title=f"queued {n}") for n in range(15)]
    model, _port = board(redis)

    model.poll_now()

    queued = {row.order_id for row in model.orders}
    assert queued == {old, legacy, *newer_queued}
    assert len(model.completed) == WORK_RECENT
    # Newest first: the two oldest are last.
    assert {row.order_id for row in model.orders[-2:]} == {old, legacy}


def test_an_order_with_no_owner_is_listed_once() -> None:
    redis = MemoryRedis()
    unowned = post(redis, title="no owner")
    redis.hdel(work_wire.work_key(unowned), "input_id")
    mine = post(redis, title="mine")
    elsewhere = post(redis, input_id="someone-else", title="not mine")
    model, _port = board(redis)

    model.poll_now()

    ids = [row.order_id for row in model.orders]
    assert sorted(ids) == sorted([unowned, mine]) and elsewhere not in ids


# --- a settled order's WORK hash expires; an unsettled one never does -------------


def test_settling_an_order_starts_the_keep_for_window_on_its_work_hash() -> None:
    redis = MemoryRedis()
    waiting = post(redis)
    done = post(redis)
    failed = post(redis)
    cancelled = post(redis)
    settle(redis, done, pr_url=f"{REPO}/pull/1")
    settle(redis, failed, cloud_wire.STATUS_ERROR)
    cloud_wire.publish_finished(
        redis, cloud_wire.cloudfinished_fields(order_id=cancelled, status=cloud_wire.STATUS_CANCELLED)
    )

    ttl = work_wire.SETTLED_WORK_TTL_SEC
    assert [redis.ttl(work_wire.work_key(o)) for o in (done, failed, cancelled)] == [ttl, ttl, ttl]
    assert redis.ttl(work_wire.work_key(waiting)) == -1
    # The outcome that claims and the board read is not given a TTL.
    assert redis.ttl(cloud_wire.cloudsettled_key(done)) == -1
    # An order whose hash is already gone is not an error.
    settle(redis, "never-posted")


def test_the_window_is_long_enough_to_outlast_an_open_pull_request() -> None:
    assert work_wire.SETTLED_WORK_TTL_SEC >= 14 * 24 * 3600


def test_a_claim_survives_while_the_work_hash_is_in_its_window() -> None:
    from samdesk_contracts.wire.claims import CLAIMED, issue_claims

    redis = MemoryRedis()
    order = work_wire.dispatch_work(
        redis, INPUT, {"repo_url": REPO, "title": "t", "instructions": "i", "issue": "42"}
    )
    settle(redis, order, pr_url=f"{REPO}/pull/9")
    assert issue_claims(redis, "acme", "widgets", set()) == {42: (CLAIMED, "")}


# --- quiet polls ----------------------------------------------------------------


def test_a_poll_that_reads_the_same_board_publishes_nothing() -> None:
    redis = MemoryRedis()
    post(redis)
    model, port = board(redis)

    model.poll_now()
    assert port.changes == 1
    for _ in range(5):
        model.poll_now()
    assert port.changes == 1 and model.polls == 6

    # A change is published, once.
    post(redis, title="another")
    model.poll_now()
    model.poll_now()
    assert port.changes == 2


def test_redis_going_down_and_coming_back_is_two_changes_not_one_per_poll() -> None:
    redis = MemoryRedis()
    post(redis)
    model, port = board(redis)
    model.poll_now()
    base = port.changes

    model.redis_url = "redis://127.0.0.1:1/0"
    model._redis = None
    model.poll_now()
    model.poll_now()
    assert model.link_down and port.changes == base + 1

    model.redis_url = ""
    model._redis = redis
    model.poll_now()
    model.poll_now()
    assert not model.link_down and port.changes == base + 2


# --- held orders survive a restart --------------------------------------------------


def test_a_launch_waiting_out_a_retry_is_launched_once_after_a_restart() -> None:
    redis = MemoryRedis()
    inbox = Inbox()
    order = post(redis, inbox)

    runtime = ScriptedRuntime(fail_first=1)
    first = manager_for(CloudFactoryManager, redis, runtime, inbox, retry_delay=3600.0)
    assert first.poll_orders() == 0
    assert first.pending_count == 1 and runtime.launches == []
    assert redis.lrange(remote_wire.cloudqueue_key(INPUT), 0, -1) == [order]

    # The back-end dies, and the provider's delay passes. Its replacement has no
    # memory of the order (the delay itself is kept: see the retry-time test).
    redis.hset(
        remote_wire.cloudqueuemeta_key(INPUT),
        mapping={order: json.dumps({"attempts": 1, "retry_at": time.time() - 1})},
    )
    runtime2 = ScriptedRuntime()
    second = manager_for(CloudFactoryManager, redis, runtime2, Inbox())
    assert second.pending_count == 0
    assert second.poll_orders() == 1
    assert runtime2.launches == [order]
    assert redis.lrange(remote_wire.cloudqueue_key(INPUT), 0, -1) == []

    # A third start finds nothing to do: the order has a run.
    runtime3 = ScriptedRuntime()
    third = manager_for(CloudFactoryManager, redis, runtime3, Inbox())
    assert third.poll_orders() == 0 and runtime3.launches == []
    third.poll_orders()
    assert runtime3.launches == []


@pytest.mark.parametrize("how", ["running", "aborted", "rejected", "failed", "handed_off", "startup_error"])
def test_a_held_id_that_was_launched_or_settled_is_never_launched(how: str) -> None:
    """The queue is a list of ids, written before the outcome: it can be stale."""
    redis = MemoryRedis()
    order = post(redis)
    queue = remote_wire.cloudqueue_key(INPUT)
    if how == "running":
        redis.hset(
            cloud_wire.cloudrun_key("bc-live"),
            mapping=cloud_wire.cloudrun_fields(
                order_id=order, repo_url=REPO, title="t", status=cloud_wire.STATUS_RUNNING
            ),
        )
    elif how == "aborted":
        settle(redis, order, cloud_wire.STATUS_ERROR)
    elif how == "rejected":
        cloud_wire.publish_finished(
            redis, cloud_wire.cloudfinished_fields(order_id=order, status=cloud_wire.STATUS_CANCELLED)
        )
    elif how == "failed":
        settle(redis, order, cloud_wire.STATUS_ERROR)
        redis.xadd(cloud_wire.CLOUDFINISHED_STREAM, {"order_id": order, "status": "error", "agent_id": "bc-x"})
    elif how == "handed_off":
        settle(redis, order, pr_url=f"{REPO}/pull/3")
    else:
        cloud_wire.publish_finished(
            redis, cloud_wire.cloudfinished_fields(order_id=order, status=cloud_wire.STATUS_STARTUP_ERROR)
        )
    redis.rpush(queue, order, order)

    runtime = ScriptedRuntime()
    manager = manager_for(CloudFactoryManager, redis, runtime, Inbox())
    for _ in range(3):
        assert manager.poll_orders() == 0
    assert runtime.launches == [] and manager.pending_count == 0
    assert redis.lrange(queue, 0, -1) == []


def test_an_expired_or_foreign_or_unlisted_hash_is_not_recovered() -> None:
    redis = MemoryRedis()
    gone = post(redis)
    del redis.hashes[work_wire.work_key(gone)]  # its TTL ran out
    foreign = post(redis, input_id="someone-else")
    unlisted = post(redis, title="a leftover hash that never reached the queue")
    broken = "no-hash-at-all"
    redis.rpush(remote_wire.cloudqueue_key(INPUT), gone, foreign, broken)

    runtime = ScriptedRuntime()
    manager = manager_for(CloudFactoryManager, redis, runtime, Inbox())
    assert manager.poll_orders() == 0
    assert runtime.launches == [] and unlisted not in runtime.launches


def test_an_order_recovered_and_launched_is_not_launched_again_by_the_same_process() -> None:
    redis = MemoryRedis()
    order = post(redis)
    redis.rpush(remote_wire.cloudqueue_key(INPUT), order)
    runtime = ScriptedRuntime()
    manager = manager_for(CloudFactoryManager, redis, runtime, Inbox())
    assert manager.poll_orders() == 1
    # Stale queue written back by something else: the run now exists.
    redis.rpush(remote_wire.cloudqueue_key(INPUT), order)
    assert manager.poll_orders() == 0
    assert runtime.launches == [order]


def test_a_recovered_order_keeps_its_attempts_and_its_retry_time() -> None:
    redis = MemoryRedis()
    inbox = Inbox()
    order = post(redis, inbox)
    first = manager_for(CloudFactoryManager, redis, ScriptedRuntime(fail_first=9), inbox, retry_delay=3600.0)
    assert first.poll_orders() == 0
    meta = redis.hgetall(remote_wire.cloudqueuemeta_key(INPUT))
    saved = json.loads(meta[order])
    assert saved["attempts"] == 1 and saved["retry_at"] > time.time() + 3000

    # The delay survives the restart: nothing is launched, and no attempt is spent.
    runtime = ScriptedRuntime()
    second = manager_for(CloudFactoryManager, redis, runtime, Inbox())
    assert second.poll_orders() == 0 and runtime.launches == []
    assert second._attempts[order] == 1 and second.pending_count == 1
    # Once the time has passed it launches.
    saved["retry_at"] = time.time() - 1
    redis.hset(remote_wire.cloudqueuemeta_key(INPUT), mapping={order: json.dumps(saved)})
    third = manager_for(CloudFactoryManager, redis, runtime, Inbox())
    assert third.poll_orders() == 1 and runtime.launches == [order]
    assert redis.hgetall(remote_wire.cloudqueuemeta_key(INPUT)) == {}


def test_a_crash_looping_back_end_gives_up_after_the_attempt_limit() -> None:
    from CloudFactoryManager.manager import MAX_LAUNCH_ATTEMPTS

    redis = MemoryRedis()
    inbox = Inbox()
    order = post(redis, inbox)
    runtime = ScriptedRuntime(fail_first=99)
    for _ in range(MAX_LAUNCH_ATTEMPTS):
        # A new process every time: nothing is remembered but Redis.
        manager = manager_for(CloudFactoryManager, redis, runtime, inbox)
        manager.poll_orders()
        inbox = Inbox()
    settled = redis.hgetall(cloud_wire.cloudsettled_key(order))
    assert settled["status"] == cloud_wire.STATUS_STARTUP_ERROR
    assert runtime.launches == []
    assert redis.lrange(remote_wire.cloudqueue_key(INPUT), 0, -1) == []
    again = manager_for(CloudFactoryManager, redis, ScriptedRuntime(), Inbox())
    assert again.poll_orders() == 0


def test_the_queue_is_written_only_when_it_changed() -> None:
    redis = MemoryRedis()
    inbox = Inbox()
    post(redis, inbox)
    manager = manager_for(CloudFactoryManager, redis, ScriptedRuntime(fail_first=9), inbox, retry_delay=3600.0)
    for _ in range(5):
        manager.poll_orders()
    # One write for the line as it first formed, one for the retry state.
    assert redis.rpushes <= 2


# --- orphans: nothing will ever launch them --------------------------------------


def test_an_order_nobody_holds_is_undelivered_not_starting_and_removable() -> None:
    redis = MemoryRedis()
    long_ago = f"{time.time() - 3600:.3f}"
    old = post(redis, title="sent while the factory was down")
    redis.hset(work_wire.work_key(old), mapping={"created": long_ago})
    held = post(redis, title="held by the back-end")
    redis.hset(work_wire.work_key(held), mapping={"created": long_ago})
    redis.rpush(remote_wire.cloudqueue_key(INPUT), held)
    fresh = post(redis, title="just sent")
    unusable = post(redis, title="no instructions")
    redis.hset(work_wire.work_key(unusable), mapping={"instructions": "", "created": long_ago})
    model, _port = board(redis)

    model.poll_now()

    rows = {row.order_id: row.status for row in model.orders}
    assert rows[old] == "undelivered" and rows[unusable] == "undelivered"
    assert rows[held] == "" and rows[fresh] == ""
    assert model.starting is True  # the held and the fresh ones are about to start
    assert model.remove_queued_order(old) is True and model.remove_queued_order(unusable) is True
    model.poll_now()
    assert old not in {row.order_id for row in model.orders}
    assert {row.order_id: row.status for row in model.completed}[old] == cloud_wire.STATUS_CANCELLED

    # No back-end launches an order that is on no line.
    runtime = ScriptedRuntime()
    manager_for(CloudFactoryManager, redis, runtime, Inbox()).poll_orders()
    assert old not in runtime.launches and unusable not in runtime.launches


def test_only_orphans_do_not_leave_the_board_starting() -> None:
    redis = MemoryRedis()
    orphan = post(redis)
    redis.hset(work_wire.work_key(orphan), mapping={"created": f"{time.time() - 3600:.3f}"})
    model, _port = board(redis)
    model.poll_now()
    assert model.starting is False and [r.status for r in model.orders] == ["undelivered"]


# --- a crash between asking Cursor and recording the agent ---------------------------


class Crash(Exception):
    """Not an AgentError: the process died, the outcome is unknown."""


class CrashingRuntime(ScriptedRuntime):
    def launch(self, order: dict) -> Any:
        self.launches.append(order["order_id"])  # Cursor created the agent...
        raise Crash("killed before CLOUDRUN was written")


def test_a_crash_after_the_agent_was_minted_never_relaunches_the_order() -> None:
    redis = MemoryRedis()
    inbox = Inbox()
    order = post(redis, inbox)
    crashing = CrashingRuntime()
    first = manager_for(CloudFactoryManager, redis, crashing, inbox)
    with pytest.raises(Crash):
        first.poll_orders()
    assert crashing.launches == [order]
    assert redis.exists(cloud_wire.cloudlaunching_key(order))

    # A restart (and the same process polling again) must not launch it again.
    runtime = ScriptedRuntime()
    for _ in range(2):
        restarted = manager_for(CloudFactoryManager, redis, runtime, Inbox())
        assert restarted.poll_orders() == 0
    assert runtime.launches == []
    settled = redis.hgetall(cloud_wire.cloudsettled_key(order))
    assert settled["status"] == cloud_wire.STATUS_ERROR and settled["agent_id"] == "launch-unknown"
    assert not redis.exists(cloud_wire.cloudlaunching_key(order))
    assert redis.lrange(remote_wire.cloudqueue_key(INPUT), 0, -1) == []


def test_a_launch_that_answered_leaves_no_mark() -> None:
    redis = MemoryRedis()
    inbox = Inbox()
    order = post(redis, inbox)
    manager = manager_for(CloudFactoryManager, redis, ScriptedRuntime(fail_first=1), inbox)
    manager.poll_orders()  # retryable startup error: it answered
    assert not redis.exists(cloud_wire.cloudlaunching_key(order))
    assert manager.poll_orders() == 1
    assert not redis.exists(cloud_wire.cloudlaunching_key(order))


# --- claims outlive the WORK hash; legacy hashes get their window -------------------


def test_a_claim_is_held_after_the_work_hash_has_expired() -> None:
    from samdesk_contracts.wire.claims import CLAIMED, issue_claims

    redis = MemoryRedis()
    order = post(redis, issue="42")
    settle(redis, order, pr_url=f"{REPO}/pull/9")
    row = redis.hgetall(cloud_wire.cloudsettled_key(order))
    assert row["issue"] == "42" and row["repo_url"] == REPO
    assert cloud_wire.parse_cloudfinished(row)["status"] == cloud_wire.STATUS_FINISHED
    # The stream entry keeps its canonical four fields.
    failed = post(redis, issue="43")
    cloud_wire.publish_finished(
        redis, cloud_wire.cloudfinished_fields(order_id=failed, status=cloud_wire.STATUS_ERROR, agent_id="bc-e")
    )
    assert set(redis.xrange(cloud_wire.CLOUDFINISHED_STREAM)[-1][1]) == {"agent_id", "order_id", "status", "pr_url"}

    del redis.hashes[work_wire.work_key(order)]  # 30 days later
    assert issue_claims(redis, "acme", "widgets", set())[42] == (CLAIMED, "")


def test_the_start_up_sweep_gives_old_settled_hashes_a_window_and_keeps_their_claim() -> None:
    from samdesk_contracts.wire.claims import CLAIMED, issue_claims

    redis = MemoryRedis()
    legacy = post(redis, issue="7")
    # Settled before this change: no issue on the row, no expiry on the hash.
    redis.hset(
        cloud_wire.cloudsettled_key(legacy),
        mapping={"order_id": legacy, "status": "finished", "agent_id": "bc-1", "pr_url": f"{REPO}/pull/1", "seq": "1"},
    )
    waiting = post(redis, issue="8")
    manager = manager_for(CloudFactoryManager, redis, ScriptedRuntime(), Inbox())

    manager.poll_orders()

    assert redis.ttl(work_wire.work_key(legacy)) == work_wire.SETTLED_WORK_TTL_SEC
    assert redis.ttl(work_wire.work_key(waiting)) == -1
    assert redis.hget(cloud_wire.cloudsettled_key(legacy), "issue") == "7"
    del redis.hashes[work_wire.work_key(legacy)]
    assert issue_claims(redis, "acme", "widgets", set())[7] == (CLAIMED, "")


def test_the_sweep_is_bounded_and_runs_once(monkeypatch: pytest.MonkeyPatch) -> None:
    import CloudFactoryManager.manager as manager_module

    monkeypatch.setattr(manager_module, "SWEEP_LIMIT", 2)
    redis = MemoryRedis()
    ids = []
    for _ in range(5):
        order = post(redis)
        redis.hset(
            cloud_wire.cloudsettled_key(order),
            mapping={"order_id": order, "status": "finished", "agent_id": "bc-1"},
        )
        ids.append(order)
    manager = manager_for(CloudFactoryManager, redis, ScriptedRuntime(), Inbox())
    manager.poll_orders()
    assert sum(redis.ttl(work_wire.work_key(o)) > 0 for o in ids) == 2
    manager.poll_orders()
    assert sum(redis.ttl(work_wire.work_key(o)) > 0 for o in ids) == 2


def test_the_remote_factory_still_recovers_its_line_in_order() -> None:
    redis = MemoryRedis()
    first, second = post(redis), post(redis)
    redis.rpush(remote_wire.cloudqueue_key(INPUT), first, second)
    redis.hset(remote_wire.cloudtarget_key(INPUT), mapping={"machine": "devbox"})

    runtime = ScriptedRuntime()
    manager = manager_for(
        CloudRemoteManager, redis, runtime, Inbox(), machines=lambda: ["devbox"], machine_poll_interval=10_000
    )
    assert manager.poll_orders() == 1
    assert runtime.launches == [first]
    # The machine is busy: the second order stays held, and is remembered.
    assert redis.lrange(remote_wire.cloudqueue_key(INPUT), 0, -1) == [second]
    restarted = manager_for(
        CloudRemoteManager, redis, ScriptedRuntime(), Inbox(), machines=lambda: ["devbox"], machine_poll_interval=10_000
    )
    assert restarted.poll_orders() == 0
    assert restarted.pending_count == 1
