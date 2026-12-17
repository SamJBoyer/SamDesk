"""Consume WORK signals, launch cloud agents, hand a PR off to GitHub.

Two loops, because the two halves have very different clocks. Orders arrive in
bursts and launch in under a second; the runs they start take minutes, and the
BE may be restarted while they are still going. So the registry on Redis
is the source of truth rather than anything held in memory:

* ``poll_orders`` reads ``WORK:<input_id>`` pub/sub (the factory member id),
  loads the ``WORK:<order_id>`` hash from that reference, launches, and writes
  ``CLOUDRUN:<agent_id>`` as soon as Cursor mints an id — before the prompt
  is accepted — so a crash in that gap leaves a run instead of a second launch.
  Leftover hashes do not start work.
* ``poll_runs`` walks that registry, asks Cursor where each run got to, and
  either hands off (first PR URL: stop the agent, and only once every run of
  it is confirmed over store the outcome; no stream entry) or
  publishes CLOUDFINISHED for a real failure. A fix whose ``ref`` is the head
  of a pull that already exists does not treat that URL as the handoff. The
  run is done when Cursor says it finished, and finished with no new URL is
  that same pull, not an error. Success for a cloud order lives on GitHub —
  the pull's ``mergeable`` field — not on ``CLOUDFINISHED``.

The order of the first loop is set by Cursor: it mints the agent id, so the
registry entry is written from inside the launch, the moment that id exists.

A launch that never happened and a run that failed are kept apart the whole way
through: ``startup_error`` may be retried, ``error`` may not, because a blind
retry of a launch that actually succeeded would open a second pull request.

GitHub issues are not told where a run stands. The ticket number rides on the
run so Issue Selector can tell from Redis which tickets are taken; the only
write this process makes to GitHub is ``Closes #N`` on the pull request it
hands off, so the merge workflow knows which issue to close.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any, Mapping, Optional

from samdesk_contracts import (
    parameters_from_env,
    redis_connect,
    AgentError,
    AgentStartupError,
    resolve_redis_url,
)
from samdesk_contracts.human_gate import (
    github_issue_kind,
    link_pr_to_issue,
    parse_github_repo,
    resolve_github_token,
)
from samdesk_contracts.wire import cloud as wire
from samdesk_contracts.wire import remote as remote_wire
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.signal import FieldInbox

POLL_INTERVAL_SEC = 1.0
# Cloud runs take minutes. Asking every second would spend the whole rate limit
# on questions rather than work.
RUN_POLL_INTERVAL_SEC = 10.0
RECONNECT_WAIT_SEC = 3.0
MAX_LAUNCH_ATTEMPTS = 3
# How many settled orders the one-time start-up sweep looks at.
SWEEP_LIMIT = 5000
# What a run hash waits to do once a failed cancel finally lands. These ride on
# the hash beside ``cancel_pending``; they are manager state, not wire fields.
SETTLE_DROP = wire.SETTLE_DROP
SETTLE_FIX_URL = wire.SETTLE_FIX_URL
SETTLE_FIX_DONE = wire.SETTLE_FIX_DONE
# A first PR URL on a new pull. The agent is stopped first; only then is the
# order reported finished and the pull linked to its issue.
SETTLE_HANDOFF = wire.SETTLE_HANDOFF
# After a handoff the factory keeps asking Cursor about the agent and cancels any
# run it finds. cursor-sdk 1.5.5 has no call that ends an agent, and an agent
# that waited for CI can be given a new run when CI fails, which pushes to the PR
# already reported finished. A CI cycle takes minutes, so 30 minutes covers one
# with slack. A run found inside the window restarts it: an agent that will not
# stay stopped is watched for another full window. The bound keeps the cost
# finite: one ``list_runs`` per agent every ``WATCH_CHECK_SEC``, then nothing.
WATCH_AFTER_HANDOFF_SEC = 1800.0
WATCH_CHECK_SEC = 30.0
_PR_NUMBER = re.compile(r"/pull/(\d+)(?:$|[/?#])")


class CloudFactoryManager:
    """Turn orders into cloud agents, and cloud agents into PR links."""

    def __init__(
        self,
        *,
        redis_url: Optional[str] = None,
        redis: Any = None,
        runtime: Any = None,
        input_id: Optional[str] = None,
        group: str = "CursorCloudFactory",
        poll_interval: float = POLL_INTERVAL_SEC,
        run_poll_interval: float = RUN_POLL_INTERVAL_SEC,
        retry_delay: float = RECONNECT_WAIT_SEC,
        github: Any = None,
    ) -> None:
        self.redis_url = resolve_redis_url(redis_url)
        self.input_id = str(input_id or "").strip() or _input_id_from_env()
        self.group = group
        self.log = logging.getLogger(f"{self.group}.manager")
        self.poll_interval = float(poll_interval)
        self.run_poll_interval = float(run_poll_interval)
        self.retry_delay = float(retry_delay)
        self._redis = redis
        self._runtime = runtime
        self._inbox: FieldInbox | None = None
        self._pending: list[tuple[str, dict[str, Any]]] = []
        self._next_run_poll = 0.0
        # Monotonic time of the next watch check, per agent. Not persisted: a
        # restart simply checks every watched agent on its first pass.
        self._watch_next: dict[str, float] = {}
        self._blocked_until: dict[str, float] = {}
        self._attempts: dict[str, int] = {}
        # What ``_persist_queue`` last wrote: it writes only on a change.
        self._retry_epoch: dict[str, float] = {}
        self._persisted: Optional[tuple[list[str], dict[str, str]]] = None
        self._swept = False
        self._ticket_kind: dict[tuple[str, str, int], str] = {}
        # Stream fallback for outcomes written before ``CLOUDSETTLED`` existed.
        # Invalidated at the start of each poll so a new stream entry is seen.
        self._finished_cache: Optional[dict[str, dict[str, str]]] = None
        # Injected GitHub stand-in. None uses ``github_request``.
        self.github = github
        # CursorRemoteFactory points this at wire.remote (REMOTERUN). The call
        # shape matches wire.cloud.
        self.wire = wire

    # --- Redis ---

    @property
    def redis(self) -> Any:
        if self._redis is None:
            self._redis = redis_connect(self.redis_url)
        return self._redis

    @property
    def runtime(self) -> Any:
        if self._runtime is None:
            from CloudFactoryManager.runtime import CursorCloudFactory

            self._runtime = CursorCloudFactory()
        return self._runtime

    def set_input_id(self, input_id: str) -> None:
        """Retarget the WORK channel. Tests rebind after a factory FE is dropped."""
        self.input_id = str(input_id or "").strip()
        if self._inbox is not None:
            self._inbox.close()
            self._inbox = None

    def ensure_listen(self) -> None:
        if not self.input_id:
            raise ValueError("CursorCloudFactory WORK input_id is not set")
        if self._inbox is None:
            self._inbox = FieldInbox(self.redis, work_wire.work_channel(self.input_id))
        self._inbox.listen()

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    # --- orders ---

    def _ingest(self) -> None:
        """Append WORK references published on this input since the last pass."""
        self.ensure_listen()
        assert self._inbox is not None
        for ref in self._inbox.drain(timeout=0.2):
            try:
                key = work_wire.parse_work_ref(ref)
                fields = work_wire.load_work(self.redis, key)
            except ValueError as exc:
                self.log.error("Unusable WORK reference: %s", exc)
                continue
            self._pending.append((key, fields))

    def poll_orders(self) -> int:
        """Drain WORK references published on this input. Returns how many launched."""
        self._finished_cache = None
        self._bind_transcripts()
        self._sweep_settled_once()
        self._ingest()
        self._requeue_open_orders()
        # Before any launch: an order is on the line while its (slow) launch
        # runs, so the board does not take it for one nobody holds.
        self._persist_queue()
        launched = 0
        still: list[tuple[str, dict[str, Any]]] = []
        for entry_id, fields in self._pending:
            if not self._launch_ready(fields):
                still.append((entry_id, fields))
                continue
            if self.handle_order(entry_id, fields):
                launched += 1
                continue
            try:
                order_id = work_wire.cloud_order_from_work(fields)["order_id"]
            except ValueError:
                continue
            if order_id in self._attempts and self._attempts[order_id] < MAX_LAUNCH_ATTEMPTS:
                still.append((entry_id, fields))
        self._pending = still
        self._persist_queue()
        return launched

    # --- the held line (survives a restart) ---

    def _queue_key(self) -> str:
        """``CLOUDQUEUE:<input_id>``, or the factory's own name for it (``self.wire``)."""
        name = getattr(self.wire, "cloudqueue_key", None) or remote_wire.cloudqueue_key
        return name(self.input_id)

    def _queue_meta_key(self) -> str:
        name = getattr(self.wire, "cloudqueuemeta_key", None) or remote_wire.cloudqueuemeta_key
        return name(self.input_id)

    def _queue_ids(self) -> list[str]:
        """Oldest-first order ids last written for this input."""
        if not self.input_id:
            return []
        try:
            raw = self.redis.lrange(self._queue_key(), 0, -1)
        except Exception:  # noqa: BLE001
            self.log.debug("Could not read the held queue", exc_info=True)
            return []
        return remote_wire.parse_queue_ids(raw)

    def _persist_queue(self) -> None:
        """Remember the in-memory line in ``CLOUDQUEUE:<input_id>``.

        ``_pending`` is memory: an order waiting out a retry, or held for a
        remote machine, would otherwise sit queued forever after a restart.
        SCAN order is not arrival order, so the line is written as a list. An
        order that already failed to launch keeps its attempt count and its
        retry time (epoch) in ``CLOUDQUEUEMETA:<input_id>``, so a restart does
        not give it a fresh set of attempts or ignore the provider's delay.
        Written only when it changed.
        """
        if not self.input_id:
            return
        ids: list[str] = []
        for _key, fields in self._pending:
            order_id = str(fields.get("order_id") or "").strip()
            if order_id and order_id not in ids:
                ids.append(order_id)
        meta: dict[str, str] = {}
        now_mono = time.monotonic()
        for order_id in ids:
            attempts = self._attempts.get(order_id, 0)
            waiting = self._blocked_until.get(order_id, 0.0) > now_mono
            if attempts or waiting:
                # The epoch time is fixed when the failure happens, so the
                # saved value does not drift (and rewrite) while it waits.
                retry_at = self._retry_epoch.get(order_id, 0.0) if waiting else 0.0
                meta[order_id] = json.dumps(
                    {"attempts": attempts, "retry_at": retry_at}, sort_keys=True
                )
        state = (ids, meta)
        if state == self._persisted:
            return
        key = self._queue_key()
        meta_key = self._queue_meta_key()
        try:
            pipe = self.redis.pipeline()
            pipe.delete(key)
            pipe.delete(meta_key)
            if ids:
                pipe.rpush(key, *ids)
            if meta:
                pipe.hset(meta_key, mapping=meta)
            pipe.execute()
            self._persisted = state
        except Exception:  # noqa: BLE001
            self.log.debug("Could not remember the held queue", exc_info=True)

    def _queue_meta(self) -> dict[str, dict[str, float]]:
        """Attempt counts and retry times saved by ``_persist_queue``."""
        try:
            raw = self.redis.hgetall(self._queue_meta_key()) or {}
        except Exception:  # noqa: BLE001
            return {}
        out: dict[str, dict[str, float]] = {}
        for order_id, text in raw.items():
            try:
                data = json.loads(text)
                out[str(order_id)] = {
                    "attempts": int(data.get("attempts") or 0),
                    "retry_at": float(data.get("retry_at") or 0.0),
                }
            except (ValueError, TypeError, AttributeError):
                continue
        return out

    def _sweep_settled_once(self) -> None:
        """Once per process: give settled orders from before the TTL its window.

        A settled order's ``WORK`` hash used to live forever. Bounded to
        ``SWEEP_LIMIT`` settled rows. For each whose hash still has no expiry:
        copy its ticket onto the settled row (so its claim outlives the hash),
        then set the expiry.
        """
        if self._swept:
            return
        self._swept = True
        seen = 0
        try:
            for key in self.redis.scan_iter(match=f"{wire.CLOUDSETTLED_PREFIX}*", count=100):
                seen += 1
                if seen > SWEEP_LIMIT:
                    break
                order_id = key[len(wire.CLOUDSETTLED_PREFIX) :]
                work_key = work_wire.work_key(order_id)
                if self.redis.ttl(work_key) != -1:
                    continue  # no hash (-2) or already expiring
                work = self.redis.hgetall(work_key) or {}
                row = self.redis.hgetall(key) or {}
                fill = {
                    name: str(value)
                    for name, value in (
                        ("issue", work.get("issue") or work.get("ticket")),
                        ("repo_url", work.get("repo_url")),
                        ("repo", work.get("repo")),
                    )
                    if value and not row.get(name)
                }
                if fill:
                    self.redis.hset(key, mapping=fill)
                work_wire.expire_settled_work(self.redis, order_id)
        except Exception:  # noqa: BLE001 - housekeeping must not stop the launcher
            self.log.warning("Could not sweep settled WORK hashes", exc_info=True)

    def _requeue_open_orders(self) -> None:
        """Pick up the orders this input was holding when the process restarted.

        A held order lives in memory until it launches. ``CLOUDQUEUE`` is the
        copy that survives this process: the ids this manager last wrote, oldest
        first. Only those ids come back, and only when the order has no run and
        no settled outcome: an order that was launched, aborted, rejected or
        finished is never launched again. A ``WORK`` hash that is not on that
        list never reached this manager's line (nothing published it here, or
        it was dropped), and hashes only expire once settled, so scanning for
        them would launch a paid agent for an old forgotten order. Leftover
        hashes do not start work.
        """
        if not self.input_id:
            return
        pending: set[str] = set()
        meta: Optional[dict[str, dict[str, float]]] = None
        for _key, fields in self._pending:
            pending.add(str(fields.get("order_id") or "").strip())
        for order_id in self._queue_ids():
            if not order_id or order_id in pending:
                continue
            try:
                fields = work_wire.load_work(self.redis, work_wire.work_key(order_id))
            except ValueError:
                continue  # the hash is gone; nothing to launch
            except Exception:  # noqa: BLE001
                self.log.debug("Could not reread held WORK %s", order_id, exc_info=True)
                continue
            if str(fields.get("input_id") or "").strip() != self.input_id:
                continue
            try:
                work_wire.cloud_order_from_work(fields)
            except ValueError:
                continue
            if self.run_for_order(order_id) is not None:
                continue
            if self.settled_order(order_id) is not None:
                continue
            if meta is None:
                meta = self._queue_meta()
            saved = meta.get(order_id)
            if saved:
                if saved["attempts"]:
                    self._attempts[order_id] = int(saved["attempts"])
                wait = saved["retry_at"] - time.time()
                if wait > 0:
                    self._blocked_until[order_id] = time.monotonic() + wait
                    self._retry_epoch[order_id] = saved["retry_at"]
            self._pending.append((work_wire.work_key(order_id), fields))
            pending.add(order_id)
            self.log.info("Order %s recovered from the held queue", order_id)

    def _launch_ready(self, fields: dict[str, Any]) -> bool:
        """Whether this pass may start the order. CursorCloudFactory always may."""
        _ = fields
        return True

    def _order_for_launch(self, order: dict[str, Any]) -> dict[str, Any]:
        return order

    def _ticket_wire(self, order: Mapping[str, Any]) -> dict[str, str]:
        """Issue number and ``owner/name`` stored on the run hash."""
        issue = str(order.get("issue") or "").strip().lstrip("#")
        repo = ""
        parsed = parse_github_repo(str(order.get("repo_url") or ""))
        if parsed:
            repo = f"{parsed[0]}/{parsed[1]}"
        elif str(order.get("repo") or "").count("/") == 1:
            repo = str(order.get("repo") or "").strip()
        return {"issue": issue, "repo": repo}

    def _run_fields(self, order: dict[str, Any], handle: Any) -> dict[str, str]:
        return self.wire.cloudrun_fields(
            order_id=order["order_id"],
            repo_url=order["repo_url"],
            title=order["title"],
            status=self.wire.STATUS_RUNNING,
            run_id=handle.run_id,
            ref=str(order.get("ref") or ""),
            **self._ticket_wire(order),
        )

    def _store_run(
        self,
        order: dict[str, Any],
        agent_id: str,
        run_id: str,
        *,
        status: str,
    ) -> None:
        """Write the live hash. ``queued`` until a run id exists, then ``running``."""
        from types import SimpleNamespace

        fields = self._run_fields(
            order, SimpleNamespace(run_id=run_id, run_key=agent_id)
        )
        fields["status"] = status
        # Optional and only when the order set it, so an ordinary run hash keeps
        # exactly the canonical CLOUDRUN fields.
        fixes_pr = str(order.get(work_wire.FIXES_PR_FIELD) or "").strip().lstrip("#")
        if fixes_pr:
            fields[work_wire.FIXES_PR_FIELD] = fixes_pr
        self.redis.hset(self.wire.cloudrun_key(agent_id), mapping=fields)

    def _call_launch(self, order: dict[str, Any], on_agent: Any) -> Any:
        """Launch, registering the agent the moment Cursor returns its id."""
        bind = getattr(self.runtime, "bind_on_agent", None)
        if callable(bind):
            bind(on_agent)
        try:
            return self.runtime.launch(order)
        finally:
            if callable(bind):
                bind(None)

    def handle_order(self, entry_id: str, fields: dict[str, Any]) -> bool:
        """Launch one order. Returns whether an agent now exists for it."""
        try:
            order = work_wire.cloud_order_from_work(fields)
        except ValueError as exc:
            self.log.error("Unusable WORK %s: %s", entry_id, exc)
            return False

        order_id = order["order_id"]
        if self.run_for_order(order_id) is not None:
            # Already launched. Launching again would open a second pull request.
            self.log.warning("Order %s already has a run; skipping", order_id)
            return False

        if self.settled_order(order_id) is not None:
            # Rejected before this pass launches: still queued, waiting out a
            # retry, or refused while the previous attempt was minting. Drop
            # the retry or poll_orders keeps the order, and on CursorRemoteFactory the
            # rest of the line stays behind it.
            self._forget_retry(order_id)
            self.log.info("Order %s already settled; skipping", order_id)
            return False

        if self._launch_outcome_unknown(order):
            return False

        wait_until = self._blocked_until.get(order_id, 0.0)
        if wait_until > time.monotonic():
            # Cursor asked for a delay. Leave it pending so it is retried on the
            # next pass rather than dropped.
            return False

        order = self._order_for_launch(order)
        created: list[str] = []
        # Durable before Cursor is asked: a crash from here to the ``CLOUDRUN``
        # write may have created a paid agent nothing names.
        self._mark_launching(order_id)

        def on_agent(agent_id: str, run_id: str = "") -> None:
            # Before ``send`` returns. A crash after this still has a hash, so
            # a restart will not launch the order a second time.
            created.append(str(agent_id))
            status = (
                self.wire.STATUS_QUEUED
                if not str(run_id or "").strip()
                else self.wire.STATUS_RUNNING
            )
            self._store_run(order, str(agent_id), str(run_id or ""), status=status)

        try:
            handle = self._call_launch(order, on_agent)
        except AgentStartupError as exc:
            # The launch has an answer (it did not start), so the mark goes.
            # Any other exception leaves it: the outcome is not known.
            self._clear_launching(order_id)
            if created:
                self._drop_run(created[-1])
            return self._launch_failed(entry_id, order, exc)
        except AgentError as exc:
            self._clear_launching(order_id)
            self.log.error("Order %s failed to launch: %s", order_id, exc)
            if created:
                self._drop_run(created[-1])
            self._finish_without_agent(order, str(exc))
            return False

        # Runtimes that do not call the hook (tests, older fakes) still register.
        self._store_run(
            order,
            handle.run_key,
            str(getattr(handle, "run_id", "") or ""),
            status=self.wire.STATUS_RUNNING,
        )
        self._clear_launching(order_id)

        # Rejected while Cursor was minting the id. The settlement is already
        # written. Drop the hash only after the VM is actually cancelled; a
        # failed cancel leaves the hash so the next poll can try again.
        self._finished_cache = None
        if self.settled_order(order_id) is not None:
            self._forget_retry(order_id)
            try:
                self.runtime.cancel(handle.run_key)
            except AgentError as exc:
                self.log.warning(
                    "Could not cancel rejected launch %s: %s", handle.run_key, exc
                )
                return False
            self._drop_run(handle.run_key)
            self.log.info(
                "Order %s was rejected during launch; dropped agent %s",
                order_id,
                handle.run_key,
            )
            return False

        self._attempts.pop(order_id, None)
        self._retry_epoch.pop(order_id, None)
        self._blocked_until.pop(order_id, None)
        self.log.info("Order %s is agent %s", order_id, handle.run_key)
        return True

    def _forget_retry(self, order_id: str) -> None:
        """A settled order is not launched again and does not hold the queue."""
        self._attempts.pop(order_id, None)
        self._blocked_until.pop(order_id, None)
        self._retry_epoch.pop(order_id, None)

    def _mark_launching(self, order_id: str) -> None:
        """``CLOUDLAUNCHING:<order_id>``. Raises when it cannot be written: no mark, no launch."""
        self.redis.hset(
            wire.cloudlaunching_key(order_id), mapping={"started": f"{time.time():.3f}"}
        )

    def _clear_launching(self, order_id: str) -> None:
        try:
            self.redis.delete(wire.cloudlaunching_key(order_id))
        except Exception:  # noqa: BLE001 - a stale mark is the safe failure
            self.log.warning("Could not clear the launch mark of %s", order_id, exc_info=True)

    def _launch_outcome_unknown(self, order: Mapping[str, Any]) -> bool:
        """A launch mark with no run: a crash left it. Never relaunch; file it as failed.

        ``on_agent`` writes the ``CLOUDRUN`` hash the moment Cursor returns an
        id. A mark that outlived the process with no run behind it means the
        process died between asking Cursor and that write, so an agent may be
        running (and will open a pull request) that nothing here tracks.
        """
        order_id = str(order["order_id"])
        if not self.redis.exists(wire.cloudlaunching_key(order_id)):
            return False
        self.log.error(
            "Order %s: a launch was started and its outcome was never recorded. "
            "Not launching again; check Cursor for an agent of this order.",
            order_id,
        )
        self._publish(order_id=order_id, status=self.wire.STATUS_ERROR, agent_id="launch-unknown")
        self._clear_launching(order_id)
        self._forget_retry(order_id)
        return True

    def _launch_failed(
        self, entry_id: str, order: dict[str, Any], exc: AgentStartupError
    ) -> bool:
        """A run that never started: retry only if Cursor said it was worth it."""
        order_id = order["order_id"]
        attempts = self._attempts.get(order_id, 0) + 1
        self._attempts[order_id] = attempts
        retryable = bool(getattr(exc, "retryable", False))

        if retryable and attempts < MAX_LAUNCH_ATTEMPTS:
            delay = float(getattr(exc, "retry_after", None) or self.retry_delay)
            self._blocked_until[order_id] = time.monotonic() + delay
            self._retry_epoch[order_id] = round(time.time() + delay, 1)
            self.log.warning(
                "Order %s could not start (attempt %d/%d), retrying in %.1fs: %s",
                order_id,
                attempts,
                MAX_LAUNCH_ATTEMPTS,
                delay,
                exc,
            )
            return False

        self.log.error("Order %s could not start: %s", order_id, exc)
        self._finish_without_agent(order, str(exc))
        self._attempts.pop(order_id, None)
        return False

    def _publish(
        self,
        *,
        order_id: str,
        status: str,
        agent_id: str = "",
        pr_url: str = "",
        stream: bool = True,
    ) -> None:
        """Durable ``CLOUDSETTLED`` row, plus the stream when ``stream`` is set."""
        self._finished_cache = None
        self.wire.publish_finished(
            self.redis,
            self.wire.cloudfinished_fields(
                order_id=order_id,
                status=status,
                agent_id=agent_id,
                pr_url=pr_url,
            ),
            stream=stream,
        )

    def _drop_run(self, agent_id: str, run: Optional[Mapping[str, Any]] = None) -> None:
        """Forget a live hash after handoff, cancel, or a launch that was abandoned."""
        key = self.wire.cloudrun_key(agent_id)
        if run is None:
            try:
                raw = self.redis.hgetall(key)
            except Exception:
                raw = None
            if raw:
                try:
                    run = self.wire.parse_cloudrun(raw)
                except ValueError:
                    run = None
        if run is not None:
            self._forget_ticket(run)
        try:
            self.redis.delete(key)
        except Exception:
            self.log.warning("Could not drop run hash %s", agent_id, exc_info=True)

    def _forget_ticket(self, source: Mapping[str, Any]) -> None:
        """The issue-kind cache is per ticket and must not grow for the process lifetime."""
        raw = str(source.get("issue") or "").strip().lstrip("#")
        if not raw.isdigit():
            return
        owner_repo = self._owner_repo(source)
        if owner_repo is None:
            return
        self._ticket_kind.pop((owner_repo[0], owner_repo[1], int(raw)), None)

    def _finish_without_agent(self, order: dict[str, Any], detail: str) -> None:
        """Report a launch that produced no agent, so the FE stops waiting."""
        self._publish(
            order_id=order["order_id"], status=self.wire.STATUS_STARTUP_ERROR
        )
        self.log.warning(
            "Order %s reported as %s: %s",
            order["order_id"],
            self.wire.STATUS_STARTUP_ERROR,
            detail or "no detail",
        )

    # --- runs ---

    def poll_runs(self, *, force: bool = False) -> int:
        """Ask Cursor about every live run. Returns how many handed off or failed."""
        self._finished_cache = None
        self._bind_transcripts()
        now = time.monotonic()
        if not force and now < self._next_run_poll:
            return 0
        self._next_run_poll = now + self.run_poll_interval
        self._follow_open_runs()

        settled = 0
        for agent_id, run in self.live_runs():
            if run.get("cancel_pending"):
                # The outcome is already recorded. Only the VM is still up.
                self._retry_cancel(agent_id, run)
                continue
            done = self.settled_order(run["order_id"])
            if done and done["status"] == self.wire.STATUS_CANCELLED:
                if self._honor_reject(agent_id, run):
                    settled += 1
                continue
            if done and done["status"] == self.wire.STATUS_ERROR:
                # Abort already filed this run as failed. Stop the VM only.
                if self._honor_failure(agent_id, run):
                    settled += 1
                continue
            try:
                state = self.runtime.poll(agent_id)
            except AgentError as exc:
                self.log.warning("Could not read agent %s: %s", agent_id, exc)
                continue
            if self._apply_state(agent_id, run, state):
                settled += 1
        self._watch_stopped()
        return settled

    def _honor_reject(self, agent_id: str, run: dict[str, str]) -> bool:
        """The FE rejected an order that already had a live agent."""
        try:
            self.runtime.cancel(agent_id)
        except AgentError as exc:
            self.log.warning("Could not cancel rejected agent %s: %s", agent_id, exc)
            return False
        # The reject already wrote the stream entry. Refresh the durable row
        # without appending a second one, then drop the live hash.
        self._publish(
            order_id=run["order_id"],
            status=self.wire.STATUS_CANCELLED,
            agent_id=agent_id,
            stream=False,
        )
        self._drop_run(agent_id, run)
        self.log.info("Agent %s cancelled after order %s was rejected", agent_id, run["order_id"])
        return True

    def _honor_failure(self, agent_id: str, run: dict[str, str]) -> bool:
        """The order is already filed as failed. Stop the VM and drop the hash.

        The front end writes ``error`` when the operator aborts a running
        agent, so the completed column keeps the ticket. Publishing again
        would add a second stream entry.
        """
        try:
            self.runtime.cancel(agent_id)
        except AgentError as exc:
            self.log.warning("Could not stop failed agent %s: %s", agent_id, exc)
            return False
        self._drop_run(agent_id, run)
        self.log.info("Agent %s stopped after order %s failed", agent_id, run["order_id"])
        return True

    def _apply_state(self, agent_id: str, run: dict[str, str], state: Any) -> bool:
        status = str(getattr(state, "status", "") or self.wire.STATUS_RUNNING)
        # ``result`` is the shared name for whatever a run produced; here it is
        # a pull request URL — a VM kill switch, not a SamDesk done flag.
        pr_url = str(getattr(state, "result", "") or "")

        # Already handed off. A later poll may come back cancelled because we
        # reaped the VM; that must not write a second stream entry.
        if run["pr_url"]:
            return False

        fixing = self._fixes_existing_branch(run)
        if fixing:
            # The branch already has a pull request, so its URL is on the run
            # from the first poll — including when the run has failed. It is
            # a handoff only once Cursor itself says the fix finished.
            if getattr(state, "provider_finished", False):
                pr_url = pr_url or self._existing_pull_url(run)
                if not pr_url:
                    return self._record_finished_fix(agent_id, run)
            else:
                pr_url = ""

        if pr_url:
            # First PR URL. The order is not finished while a run of this agent
            # can still push to the PR, so stop the agent first: the board shows
            # it as running ("PR open, stopping agent") until the stop is
            # confirmed, and ``finished`` is written only then. A failed stop
            # keeps the hash (``cancel_pending``) and every later poll retries
            # it alone. Call runtime.cancel, not self.cancel: the manager method
            # writes cancelled and would look like the operator killed a
            # successful run.
            #
            # A fix on an existing branch stores the URL on the hash once the
            # agent is stopped (a hash with a URL is no longer polled) and does
            # not write ``Closes #N``: the number is the pull itself.
            self.log.info(
                "Agent %s has a pull request (%s); stopping the agent before "
                "the order is reported finished",
                agent_id,
                pr_url,
            )
            return self._hand_off(
                agent_id, run, SETTLE_FIX_URL if fixing else SETTLE_HANDOFF, pr_url
            )

        if status == self.wire.STATUS_FINISHED:
            # Runtime must not return this; a success with no PR is a failed run.
            status = self.wire.STATUS_ERROR

        changed = status != run["status"]
        if changed and status not in {
            self.wire.STATUS_ERROR,
            self.wire.STATUS_CANCELLED,
            self.wire.STATUS_STARTUP_ERROR,
        }:
            self.redis.hset(
                self.wire.cloudrun_key(agent_id),
                mapping={"status": status},
            )
        if status not in {
            self.wire.STATUS_ERROR,
            self.wire.STATUS_CANCELLED,
            self.wire.STATUS_STARTUP_ERROR,
        }:
            return False

        self._publish(
            order_id=run["order_id"],
            status=status,
            agent_id=agent_id,
        )
        # A run that failed may still be spending. Stop it, and keep the hash
        # (``cancel_pending``) until it is stopped: the failure is already
        # recorded, so the retry only cancels. Cancelled and startup_error mean
        # Cursor already has nothing running.
        if status != self.wire.STATUS_ERROR or self._stop_vm(
            agent_id, run, {"settle": SETTLE_DROP}
        ):
            self._drop_run(agent_id, run)
        if status == self.wire.STATUS_CANCELLED:
            self.log.info("Agent %s %s", agent_id, status)
        else:
            self.log.warning(
                "Agent %s %s: %s",
                agent_id,
                status,
                str(getattr(state, "detail", "") or "") or "no detail",
            )
        return True

    def _fixes_existing_branch(self, run: Mapping[str, Any]) -> bool:
        """True when this order was sent to fix a branch that already has a PR.

        An order that names the pull (``fixes_pr``, set by Merge Resolver) is a
        fix whatever its head branch is called, so a pull whose head is ``dev``
        or ``main`` does not open a second pull. Without
        that field the branch decides: Merge Resolver sets ``ref`` to the pull's
        head, and an empty ref, or one of the base heads the runtime clones
        from, still opens a new pull request, and the first URL is the handoff.
        """
        if str(run.get(work_wire.FIXES_PR_FIELD) or "").strip().lstrip("#"):
            return True
        ref = str(run.get("ref") or "").strip()
        if not ref:
            return False
        from CloudFactoryManager.runtime import BASE_BRANCH_CANDIDATES

        return ref not in BASE_BRANCH_CANDIDATES

    def _existing_pull_url(self, run: Mapping[str, Any]) -> str:
        """The pull this fix was ordered against, when the run did not open one.

        Merge Resolver stores the pull number in ``issue``. Cursor often omits
        ``pr_url`` for a branch it did not open, and a finish with no URL
        would otherwise be reported as an error.
        """
        number = str(
            run.get(work_wire.FIXES_PR_FIELD) or run.get("issue") or ""
        ).strip().lstrip("#")
        if not number.isdigit():
            return ""
        repo = str(run.get("repo") or "").strip()
        if repo.count("/") != 1:
            parsed = parse_github_repo(str(run.get("repo_url") or ""))
            if not parsed:
                return ""
            repo = f"{parsed[0]}/{parsed[1]}"
        return f"https://github.com/{repo}/pull/{number}"

    def _record_finished_fix(self, agent_id: str, run: Mapping[str, Any]) -> bool:
        """Cursor finished a fix and neither side could name the pull.

        That is not an error and not a new pull request. Stop watching the
        run. ``CLOUDFINISHED`` stays failure and cancel only.
        """
        return self._hand_off(agent_id, run, SETTLE_FIX_DONE)

    # --- stopping the VM ---

    def _stop_vm(
        self, agent_id: str, run: Mapping[str, Any], settle: Mapping[str, str]
    ) -> bool:
        """Cancel the VM. False means it may still be running and billing.

        On failure the hash is kept and marked ``cancel_pending`` with what to
        do once the cancel lands (``settle``, ``settle_url``), so ``poll_runs``
        retries the cancel on every pass before anything is dropped.
        """
        try:
            self.runtime.cancel(agent_id)
            return True
        except AgentError as exc:
            self.log.warning(
                "Could not cancel agent %s; will retry on the next poll: %s", agent_id, exc
            )
        try:
            self.redis.hset(
                self.wire.cloudrun_key(agent_id),
                mapping={"cancel_pending": "1", **dict(settle)},
            )
        except Exception:  # noqa: BLE001 - the hash stays either way
            self.log.warning("Could not mark %s for a cancel retry", agent_id, exc_info=True)
        return False

    def _hand_off(
        self, agent_id: str, run: Mapping[str, Any], settle: str, url: str = ""
    ) -> bool:
        """Stop an agent that has produced its pull, then record the handoff.

        The hash is marked first, so the board shows the order still running
        (``LIVE_STOPPING_WITH_PR``) while the stop is confirmed, and so a failed
        stop is retried by ``poll_runs`` with what to record once it lands.
        """
        marks = {"cancel_pending": "1", "settle": settle, "settle_url": url}
        try:
            self.redis.hset(self.wire.cloudrun_key(agent_id), mapping=marks)
        except Exception:  # noqa: BLE001 - the stop below still runs
            self.log.warning("Could not mark %s as stopping", agent_id, exc_info=True)
        return self._retry_cancel(agent_id, {**run, **marks}, first=True)

    def _retry_cancel(
        self, agent_id: str, run: Mapping[str, Any], *, first: bool = False
    ) -> bool:
        """Cancel an agent, then finish what was waiting on that stop.

        ``runtime.cancel`` returns only when no run of the agent is live, so
        what follows (``finished``, the issue link, the hash) is never written
        for an agent that may still be working.
        """
        try:
            self.runtime.cancel(agent_id)
        except AgentError as exc:
            self.log.warning(
                "Could not stop agent %s yet; the order stays running: %s", agent_id, exc
            )
            return False
        key = self.wire.cloudrun_key(agent_id)
        settle = str(run.get("settle") or SETTLE_DROP)
        url = str(run.get("settle_url") or "")
        if settle == SETTLE_HANDOFF:
            self._link_pull_request(run, url)
            self._publish(
                order_id=run["order_id"],
                status=self.wire.STATUS_FINISHED,
                agent_id=agent_id,
                pr_url=url,
                stream=False,
            )
            self._drop_run(agent_id, dict(run))
            self.log.info("Agent %s stopped and handed off to GitHub -> %s", agent_id, url)
        elif settle == SETTLE_FIX_URL:
            self.redis.hset(key, mapping={"pr_url": url})
            self.redis.hdel(key, "cancel_pending", "settle", "settle_url")
            self.log.info("Agent %s stopped; its fix is on %s", agent_id, url)
        elif settle == SETTLE_FIX_DONE:
            self.redis.hset(key, mapping={"status": self.wire.STATUS_FINISHED})
            self.redis.hdel(key, "cancel_pending", "settle", "settle_url")
            self.log.info(
                "Agent %s stopped; its fix on %s is finished",
                agent_id,
                str(run.get("ref") or "") or "its branch",
            )
        else:
            self._drop_run(agent_id, dict(run))
            if not first:
                self.log.info("Agent %s cancelled on retry", agent_id)
        if settle != SETTLE_DROP:
            self._start_watch(agent_id, run)
        return True

    # --- watching a stopped agent ---

    def _watch_key(self, agent_id: str) -> str:
        """``CLOUDRUNWATCH:<id>`` (``REMOTERUNWATCH:<id>`` on the remote board).

        Outside the ``<prefix>*`` scan of the run registry, so nothing that reads
        live runs or claims a ticket sees a watched agent.
        """
        return f"{self.wire.CLOUDRUN_PREFIX.rstrip(':')}WATCH:{agent_id}"

    def _start_watch(self, agent_id: str, run: Mapping[str, Any]) -> None:
        """Keep checking a stopped agent for ``WATCH_AFTER_HANDOFF_SEC``."""
        key = self._watch_key(agent_id)
        # The stop that just landed is the first check.
        self._watch_next[agent_id] = time.monotonic() + WATCH_CHECK_SEC
        try:
            self.redis.hset(
                key,
                mapping={
                    "order_id": str(run.get("order_id") or ""),
                    "until": f"{time.time() + WATCH_AFTER_HANDOFF_SEC:.3f}",
                    "relapses": "0",
                },
            )
            self._expire_watch(key)
        except Exception:  # noqa: BLE001 - a missed watch must not undo the handoff
            self.log.warning("Could not start watching %s", agent_id, exc_info=True)

    def _expire_watch(self, key: str) -> None:
        """Backstop only: the check removes the key when the window ends."""
        self.redis.expire(key, max(60, int(WATCH_AFTER_HANDOFF_SEC * 4)))

    def _watch_stopped(self) -> None:
        """Cancel any run a handed-off agent has started since.

        ``runtime.cancel`` lists every run of the agent (logged: agent id, run
        ids, statuses) and cancels the live ones, returning their ids. Any id
        is a run the agent started after it was reported finished: it is logged
        as a warning and kept on the watch key (``relapses``), and the window
        restarts.
        """
        pattern = f"{self._watch_key('')}*"
        try:
            keys = list(self.redis.scan_iter(match=pattern, count=100))
        except Exception:  # noqa: BLE001
            self.log.debug("Could not scan the watched agents", exc_info=True)
            return
        now = time.monotonic()
        live = set()
        for key in keys:
            agent_id = key[len(pattern) - 1 :]
            live.add(agent_id)
            if now < self._watch_next.get(agent_id, 0.0):
                continue
            self._watch_next[agent_id] = now + WATCH_CHECK_SEC
            try:
                fields = self.redis.hgetall(key)
                until = float(fields.get("until") or 0)
            except Exception:  # noqa: BLE001
                continue
            window_over = time.time() >= until
            try:
                found = list(self.runtime.cancel(agent_id) or [])
            except AgentError as exc:
                self.log.warning(
                    "Watch of handed-off agent %s: could not confirm it is stopped: %s",
                    agent_id,
                    exc,
                )
                found = []
            if found:
                total = int(fields.get("relapses") or 0) + len(found)
                self.log.warning(
                    "Handed-off agent %s started run(s) %s after its order was "
                    "reported finished; cancelled (%d so far)",
                    agent_id,
                    ", ".join(found),
                    total,
                )
                try:
                    self.redis.hset(
                        key,
                        mapping={
                            "relapses": str(total),
                            "until": f"{time.time() + WATCH_AFTER_HANDOFF_SEC:.3f}",
                        },
                    )
                    self._expire_watch(key)
                except Exception:  # noqa: BLE001
                    self.log.debug("Could not extend the watch of %s", agent_id, exc_info=True)
            elif window_over:
                self.log.info("Stopped watching handed-off agent %s: no live run", agent_id)
                try:
                    self.redis.delete(key)
                except Exception:  # noqa: BLE001
                    self.log.debug("Could not end the watch of %s", agent_id, exc_info=True)
                self._watch_next.pop(agent_id, None)
        for gone in set(self._watch_next) - live:
            del self._watch_next[gone]

    def _bind_transcripts(self) -> None:
        """Let a dead Send stream see whether ``CLOUDRUN`` is still open."""
        if getattr(self, "_transcript_bound", False):
            return
        bind = getattr(self.runtime, "bind_run_open", None)
        if not callable(bind):
            return
        bind(self._transcript_still_open)
        self._transcript_bound = True

    def _transcript_still_open(self, agent_id: str) -> bool:
        """True while the registry says the VM is still writing and has no PR."""
        try:
            raw = self.redis.hgetall(self.wire.cloudrun_key(agent_id))
        except Exception:  # noqa: BLE001 — a missed read keeps the transcript
            self.log.debug("Could not read %s for the transcript", agent_id, exc_info=True)
            return True
        if not raw:
            # The hash is written before the transcript starts. Missing means
            # it was dropped (handoff, cancel, error), so the follow should stop.
            # A Redis error takes the except path above and keeps the transcript.
            try:
                if not self.redis.exists(self.wire.cloudrun_key(agent_id)):
                    return False
            except Exception:
                return True
            return True
        try:
            run = self.wire.parse_cloudrun(raw)
        except ValueError:
            return True
        if run["pr_url"]:
            return False
        # ``queued`` is the gap after Cursor mints an id and before the run id
        # exists. The follow must not treat that as already finished.
        return run["status"] in {self.wire.STATUS_RUNNING, self.wire.STATUS_QUEUED}

    def _follow_open_runs(self) -> None:
        """Reattach transcripts for runs that outlived this process.

        ``bc-`` ids survive a restart; the Send stream does not. One follow
        per agent, and only while the hash is still ``running`` with a
        ``run_id`` and no ``pr_url`` — ``live_runs`` already drops the rest.
        """
        follow = getattr(self.runtime, "follow", None)
        if not callable(follow):
            return
        for agent_id, run in self.live_runs():
            run_id = str(run.get("run_id") or "").strip()
            if not run_id:
                continue
            try:
                follow(agent_id, run_id)
            except Exception as exc:  # noqa: BLE001 — status polls must still run
                self.log.warning("Could not follow %s: %s", agent_id, exc)

    def live_runs(self) -> list[tuple[str, dict[str, str]]]:
        """Runs still on a Cursor VM: not failed, not cancelled, not handed off."""
        out: list[tuple[str, dict[str, str]]] = []
        for key in self.redis.scan_iter(
            match=f"{self.wire.CLOUDRUN_PREFIX}*", count=100
        ):
            fields = self.redis.hgetall(key)
            try:
                run = self.wire.parse_cloudrun(fields)
            except ValueError as exc:
                self.log.warning("Unusable %s: %s", key, exc)
                continue
            if run["status"] in self.wire.TERMINAL_STATUSES or run["pr_url"]:
                continue
            # Manager-only fields, absent on most hashes. ``parse_cloudrun``
            # keeps only the canonical ones.
            for extra in (
                work_wire.FIXES_PR_FIELD,
                "cancel_pending",
                "settle",
                "settle_url",
            ):
                run[extra] = str(fields.get(extra) or "").strip()
            out.append((self.wire.agent_id_from_key(key), run))
        return out

    def run_for_order(self, order_id: str) -> Optional[str]:
        """The agent id launched for an order, if one already was."""
        for key in self.redis.scan_iter(
            match=f"{self.wire.CLOUDRUN_PREFIX}*", count=100
        ):
            if self.redis.hget(key, "order_id") == order_id:
                return self.wire.agent_id_from_key(key)
        return None

    def _finished_by_order(self) -> dict[str, dict[str, str]]:
        """Stream fallback for outcomes that predate ``CLOUDSETTLED``.

        Pages the whole capped stream. The newest 200 are not enough: both
        factories share ``CLOUDFINISHED``, and a cancel past that window is
        still settled.
        """
        if self._finished_cache is not None:
            return self._finished_cache
        by_order: dict[str, dict[str, str]] = {}
        end = "+"
        seen = 0
        page = 200
        limit = int(self.wire.CLOUDFINISHED_MAXLEN)
        while seen < limit:
            try:
                entries = self.redis.xrevrange(
                    self.wire.CLOUDFINISHED_STREAM,
                    max=end,
                    min="-",
                    count=page,
                )
            except Exception:
                self.log.debug("Could not read CLOUDFINISHED", exc_info=True)
                break
            if not entries:
                break
            for entry_id, fields in entries:
                seen += 1
                try:
                    parsed = self.wire.parse_cloudfinished(fields)
                except ValueError:
                    continue
                by_order.setdefault(parsed["order_id"], parsed)
            if len(entries) < page or seen >= limit:
                break
            last_id = entries[-1][0]
            nxt = f"({last_id}"
            if nxt == end:
                break
            end = nxt
        self._finished_cache = by_order
        return by_order

    def settled_order(self, order_id: str) -> Optional[dict[str, str]]:
        """The outcome for this order, including one the stream has trimmed."""
        order_id = str(order_id or "").strip()
        if not order_id:
            return None
        try:
            raw = self.redis.hgetall(self.wire.cloudsettled_key(order_id))
        except Exception:
            raw = None
        if raw:
            try:
                return self.wire.parse_cloudfinished(raw)
            except ValueError:
                pass
        return self._finished_by_order().get(order_id)

    def reject(self, order_id: str) -> bool:
        """Refuse an order. Unlaunched orders finish as cancelled with no agent."""
        order_id = str(order_id or "").strip()
        if not order_id:
            return False
        self._finished_cache = None
        if self.settled_order(order_id) is not None:
            return False
        agent_id = self.run_for_order(order_id)
        if agent_id:
            return self._stop_agent(agent_id, self.wire.STATUS_CANCELLED)
        self._publish(order_id=order_id, status=self.wire.STATUS_CANCELLED)
        self.log.info("Order %s rejected", order_id)
        return True

    def cancel(self, agent_id: str) -> bool:
        """Abort a running agent.

        The order is filed as ``error`` and stays on the completed queue.
        The live hash is dropped so the running column and the machine free up.
        """
        stopped = self._stop_agent(agent_id, self.wire.STATUS_ERROR)
        if stopped:
            self.log.info("Agent %s aborted as failed", agent_id)
        return stopped

    def _stop_agent(self, agent_id: str, status: str) -> bool:
        key = self.wire.cloudrun_key(agent_id)
        if not self.redis.exists(key):
            return False
        try:
            self.runtime.cancel(agent_id)
        except AgentError as exc:
            self.log.warning("Could not cancel %s: %s", agent_id, exc)
            return False
        run = self.wire.parse_cloudrun(self.redis.hgetall(key))
        self._publish(
            order_id=run["order_id"],
            status=status,
            agent_id=agent_id,
        )
        self._drop_run(agent_id, run)
        return True

    # --- issue linking ---

    def _github_ready(self) -> bool:
        return self.github is not None or bool(resolve_github_token())

    def _ticket(self, source: Mapping[str, Any]) -> Optional[tuple[str, str, int]]:
        """``(owner, repo, number)`` when this map names a GitHub issue.

        ``None`` is expected for an order with no ticket and for a pull number
        (Merge Resolver). It is a warning when a ticket exists but GitHub
        cannot be asked about it, because the merge would then not close it.
        """
        raw = str(source.get("issue") or "").strip().lstrip("#")
        if not raw.isdigit():
            return None
        number = int(raw)
        if not self._github_ready():
            self.log.warning(
                "Issue #%s not linked to its pull request: no GH_TOKEN or GITHUB_TOKEN",
                number,
            )
            return None
        owner_repo = self._owner_repo(source)
        if owner_repo is None:
            return None
        owner, repo = owner_repo
        key = (owner, repo, number)
        kind = self._ticket_kind.get(key)
        if kind is None:
            kind = github_issue_kind(owner, repo, number, api=self.github)
            if not kind:
                self.log.warning(
                    "Issue #%s not linked to its pull request: %s/%s #%s could not be read",
                    number,
                    owner,
                    repo,
                    number,
                )
                return None
            self._ticket_kind[key] = kind
        if kind != "issue":
            return None
        return owner, repo, number

    def _owner_repo(self, source: Mapping[str, Any]) -> Optional[tuple[str, str]]:
        repo = str(source.get("repo") or "").strip()
        if repo.count("/") == 1 and "://" not in repo and not repo.startswith("git@"):
            owner, name = repo.split("/", 1)
            if owner and name:
                return owner, name
        return parse_github_repo(str(source.get("repo_url") or repo))

    def _link_pull_request(self, run: Mapping[str, Any], pr_url: str) -> None:
        ticket = self._ticket(run)
        if ticket is None:
            return
        match = _PR_NUMBER.search(pr_url or "")
        if not match:
            return
        owner, repo, number = ticket
        ok, err = link_pr_to_issue(
            owner, repo, int(match.group(1)), number, api=self.github
        )
        if not ok:
            self.log.warning("Could not link PR %s to issue #%s: %s", pr_url, number, err)

    # --- loop ---

    def poll_once(self) -> int:
        return self.poll_orders() + self.poll_runs()

    def run_forever(self) -> None:
        self.log.info(
            "%s up: listening on %s (WORK hashes are the contract)",
            type(self).__name__,
            work_wire.work_channel(self.input_id) if self.input_id else "(no input)",
        )
        from samdesk_contracts import node_should_stop

        try:
            while not node_should_stop():
                try:
                    self.poll_once()
                    time.sleep(self.poll_interval)
                except KeyboardInterrupt:
                    self.log.info("Interrupted; shutting down")
                    return
                except Exception:  # noqa: BLE001 - a long-lived BE outlives Redis restarts
                    self.log.exception("Poll failed; retrying in %.1fs", RECONNECT_WAIT_SEC)
                    if self._inbox is not None:
                        self._inbox.close()
                        self._inbox = None
                    time.sleep(RECONNECT_WAIT_SEC)
        finally:
            closer = getattr(self._runtime, "close", None)
            if callable(closer):
                closer()
            if self._inbox is not None:
                self._inbox.close()
                self._inbox = None


def _input_id_from_env() -> str:
    params = parameters_from_env()
    member = str(params.get("MEMBER_ID") or "").strip()
    if member:
        return member
    unique = str(os.environ.get("SAMDESK_UNIQUE_ID") or "").strip()
    return unique


def main() -> None:
    CloudFactoryManager().run_forever()


if __name__ == "__main__":
    main()
