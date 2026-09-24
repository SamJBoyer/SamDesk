"""Consume WORK signals, launch cloud agents, hand a PR off to GitHub.

Two loops, because the two halves have very different clocks. Orders arrive in
bursts and launch in under a second; the runs they start take minutes, and the
BE may be restarted while they are still going. So the registry on Redis
is the source of truth rather than anything held in memory:

* ``poll_orders`` reads ``WORK:<sink_id>`` pub/sub (the factory member id),
  loads the ``WORK:<order_id>`` hash from that reference, launches, and writes
  ``CLOUDRUN:<agent_id>`` before it does anything else it could fail at.
  Leftover hashes do not start work.
* ``poll_runs`` walks that registry, asks Cursor where each run got to, and
  either hands off (first PR URL: store it, cancel the VM, no stream entry) or
  publishes CLOUDFINISHED for a real failure. Success for a cloud order lives
  on GitHub — the pull's ``mergeable`` field — not on
  ``CLOUDFINISHED``.

The order of the first loop is set by Cursor: it mints the agent id, so the
registry entry can only be written after the launch.

A launch that never happened and a run that failed are kept apart the whole way
through: ``startup_error`` may be retried, ``error`` may not, because a blind
retry of a launch that actually succeeded would open a second pull request.

The same transitions update the GitHub issue. The ticket number lives on the
run, and this process is what writes the label, so a closed canvas cannot
leave ``in-progress`` stuck on a launch that never started.
"""

from __future__ import annotations

import logging
import os
import re
import socket
import time
from typing import Any, Mapping, Optional

from megadesk_contracts import (
    parameters_from_env,
    redis_connect,
    AgentError,
    AgentStartupError,
    resolve_redis_url,
)
from megadesk_contracts.human_gate import (
    LABEL_AGENT_FAILED,
    LABEL_AGENT_READY,
    LABEL_DISPATCHED,
    LABEL_IN_PROGRESS,
    LABEL_IN_REVIEW,
    closing_issue_numbers,
    github_issue_kind,
    issue_status,
    link_pr_to_issue,
    list_labeled_issues,
    list_open_pr_texts,
    parse_github_repo,
    resolve_github_token,
)
from megadesk_contracts.wire import cloud as wire
from megadesk_contracts.wire import work as work_wire
from megadesk_contracts.wire.signal import FieldInbox

log = logging.getLogger("cloud_factory.manager")

POLL_INTERVAL_SEC = 1.0
# Cloud runs take minutes. Asking every second would spend the whole rate limit
# on questions rather than work.
RUN_POLL_INTERVAL_SEC = 10.0
RECONNECT_WAIT_SEC = 3.0
MAX_LAUNCH_ATTEMPTS = 3
# A crash can skip every label transition. Sweeping on each pass would spend
# the GitHub budget on the same list; once a minute is enough to catch it.
SWEEP_INTERVAL_SEC = 60.0
# While ``runtime.launch`` is still blocking, the run hash does not exist yet.
# The other factory's sweep would otherwise mark the ticket lost. The deadline
# is wall-clock so both processes read the same WORK hash.
CLAIM_TTL_SEC = 300.0
CLAIM_FIELD = "issue_claim"
_PR_NUMBER = re.compile(r"/pull/(\d+)(?:$|[/?#])")
# Labels a sweep may reset. ``in-review`` has a pull request; leave it for the
# merge workflow. ``agent-failed`` is already the reset state.
_STALE_LABELS = (LABEL_DISPATCHED, LABEL_IN_PROGRESS)


class CloudFactoryManager:
    """Turn orders into cloud agents, and cloud agents into PR links."""

    def __init__(
        self,
        *,
        redis_url: Optional[str] = None,
        redis: Any = None,
        runtime: Any = None,
        sink_id: Optional[str] = None,
        group: str = "cloud_factory",
        consumer: Optional[str] = None,
        poll_interval: float = POLL_INTERVAL_SEC,
        run_poll_interval: float = RUN_POLL_INTERVAL_SEC,
        retry_delay: float = RECONNECT_WAIT_SEC,
        github: Any = None,
    ) -> None:
        self.redis_url = resolve_redis_url(redis_url)
        self.sink_id = str(sink_id or "").strip() or _sink_id_from_env()
        self.group = group
        self.consumer = consumer or f"{socket.gethostname()}-{os.getpid()}"
        self.poll_interval = float(poll_interval)
        self.run_poll_interval = float(run_poll_interval)
        self.retry_delay = float(retry_delay)
        self._redis = redis
        self._runtime = runtime
        self._inbox: FieldInbox | None = None
        self._pending: list[tuple[str, dict[str, Any]]] = []
        self._next_run_poll = 0.0
        self._blocked_until: dict[str, float] = {}
        self._attempts: dict[str, int] = {}
        self._next_sweep = 0.0
        self._ticket_kind: dict[tuple[str, str, int], str] = {}
        # Injected GitHub stand-in. None uses ``github_request``.
        self.github = github
        # CloudRemote points this at wire.remote (REMOTERUN). The call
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

    def set_sink_id(self, sink_id: str) -> None:
        """Retarget the WORK channel. Tests rebind after a factory FE is dropped."""
        self.sink_id = str(sink_id or "").strip()
        if self._inbox is not None:
            self._inbox.close()
            self._inbox = None

    def ensure_listen(self) -> None:
        if not self.sink_id:
            raise ValueError("CloudFactory WORK sink_id is not set")
        if self._inbox is None:
            self._inbox = FieldInbox(self.redis, work_wire.work_channel(self.sink_id))
        self._inbox.listen()

    def ensure_group(self) -> None:
        """Subscribe for execution signals. Name kept for existing callers."""
        self.ensure_listen()

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    # --- orders ---

    def _ingest(self) -> None:
        """Append WORK references published on this sink since the last pass."""
        self.ensure_listen()
        assert self._inbox is not None
        for ref in self._inbox.drain(timeout=0.2):
            try:
                key = work_wire.parse_work_ref(ref)
                fields = work_wire.load_work(self.redis, key)
            except ValueError as exc:
                log.error("Unusable WORK reference: %s", exc)
                continue
            self._pending.append((key, fields))

    def poll_orders(self) -> int:
        """Drain WORK references published on this sink. Returns how many launched."""
        self._bind_transcripts()
        self._ingest()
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
        return launched

    def _launch_ready(self, fields: dict[str, Any]) -> bool:
        """Whether this pass may start the order. CloudFactory always may."""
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
            **self._ticket_wire(order),
        )

    def handle_order(self, entry_id: str, fields: dict[str, Any]) -> bool:
        """Launch one order. Returns whether an agent now exists for it."""
        try:
            order = work_wire.cloud_order_from_work(fields)
        except ValueError as exc:
            log.error("Unusable WORK %s: %s", entry_id, exc)
            return False

        order_id = order["order_id"]
        if self.run_for_order(order_id) is not None:
            # Already launched. Launching again would open a second pull request.
            log.warning("Order %s already has a run; skipping", order_id)
            return False

        if self.settled_order(order_id) is not None:
            # Rejected (or otherwise finished) before we got to it — most
            # often from the FE reject button while this order sat in queue.
            log.info("Order %s already settled; skipping", order_id)
            return False

        wait_until = self._blocked_until.get(order_id, 0.0)
        if wait_until > time.monotonic():
            # Cursor asked for a delay. Leave it pending so it is retried on the
            # next pass rather than dropped.
            return False

        order = self._order_for_launch(order)
        order = self._claim_ticket(order, entry_id)
        try:
            handle = self.runtime.launch(order)
        except AgentStartupError as exc:
            return self._launch_failed(entry_id, order, exc)
        except AgentError as exc:
            log.error("Order %s failed to launch: %s", order_id, exc)
            self._finish_without_agent(order, str(exc))
            return False

        # Rejected while Cursor was still minting the id: drop the agent rather
        # than registering a run the operator already refused.
        if self.settled_order(order_id) is not None:
            try:
                self.runtime.cancel(handle.run_key)
            except AgentError as exc:
                log.warning(
                    "Could not cancel rejected launch %s: %s", handle.run_key, exc
                )
            log.info(
                "Order %s was rejected during launch; dropped agent %s",
                order_id,
                handle.run_key,
            )
            return False

        # Registered as soon as Cursor mints an id, so a crash leaves a visible
        # run rather than an order that silently launched nothing.
        self.redis.hset(
            self.wire.cloudrun_key(handle.run_key),
            mapping=self._run_fields(order, handle),
        )
        self._write_status(order, LABEL_IN_PROGRESS)
        self._attempts.pop(order_id, None)
        self._blocked_until.pop(order_id, None)
        log.info("Order %s is agent %s", order_id, handle.run_key)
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
            log.warning(
                "Order %s could not start (attempt %d/%d), retrying in %.1fs: %s",
                order_id,
                attempts,
                MAX_LAUNCH_ATTEMPTS,
                delay,
                exc,
            )
            return False

        log.error("Order %s could not start: %s", order_id, exc)
        self._finish_without_agent(order, str(exc))
        self._attempts.pop(order_id, None)
        return False

    def _finish_without_agent(self, order: dict[str, Any], detail: str) -> None:
        """Report a launch that produced no agent, so the FE stops waiting."""
        self.redis.xadd(
            self.wire.CLOUDFINISHED_STREAM,
            self.wire.cloudfinished_fields(
                order_id=order["order_id"], status=self.wire.STATUS_STARTUP_ERROR
            ),
        )
        reason = f"could not start: {detail}" if detail else "could not start"
        self._write_status(order, LABEL_AGENT_FAILED, reason=reason)
        log.info("Order %s reported as %s: %s", order["order_id"], self.wire.STATUS_STARTUP_ERROR, detail)

    # --- runs ---

    def poll_runs(self, *, force: bool = False) -> int:
        """Ask Cursor about every live run. Returns how many handed off or failed."""
        self._bind_transcripts()
        now = time.monotonic()
        if not force and now < self._next_run_poll:
            return 0
        self._next_run_poll = now + self.run_poll_interval
        self._follow_open_runs()

        settled = 0
        already = self._finished_by_order()
        for agent_id, run in self.live_runs():
            done = already.get(run["order_id"])
            if done and done["status"] == self.wire.STATUS_CANCELLED:
                if self._honor_reject(agent_id, run):
                    settled += 1
                continue
            try:
                state = self.runtime.poll(agent_id)
            except AgentError as exc:
                log.warning("Could not read agent %s: %s", agent_id, exc)
                continue
            if self._apply_state(agent_id, run, state):
                settled += 1
        return settled

    def _honor_reject(self, agent_id: str, run: dict[str, str]) -> bool:
        """The FE rejected an order that already had a live agent."""
        try:
            self.runtime.cancel(agent_id)
        except AgentError as exc:
            log.warning("Could not cancel rejected agent %s: %s", agent_id, exc)
            return False
        self.redis.hset(
            self.wire.cloudrun_key(agent_id), "status", self.wire.STATUS_CANCELLED
        )
        self._write_status(run, LABEL_AGENT_READY)
        log.info("Agent %s cancelled after order %s was rejected", agent_id, run["order_id"])
        return True

    def _apply_state(self, agent_id: str, run: dict[str, str], state: Any) -> bool:
        status = str(getattr(state, "status", "") or self.wire.STATUS_RUNNING)
        # ``result`` is the shared name for whatever a run produced; here it is
        # a pull request URL — a VM kill switch, not a MegaDesk done flag.
        pr_url = str(getattr(state, "result", "") or "")

        # Already handed off. A later poll may come back cancelled because we
        # reaped the VM; that must not write a second stream entry.
        if run["pr_url"]:
            return False

        if pr_url:
            # First PR URL: leave status running, store the URL, cancel the VM
            # so a later commit cannot open a second PR. Do not XADD
            # CLOUDFINISHED — success lives on GitHub. Call runtime.cancel,
            # not self.cancel: the manager method writes cancelled and would
            # look like the operator killed a successful run.
            self.redis.hset(
                self.wire.cloudrun_key(agent_id),
                mapping={"pr_url": pr_url},
            )
            self._link_pull_request(run, pr_url)
            self._write_status(run, LABEL_IN_REVIEW)
            try:
                self.runtime.cancel(agent_id)
            except AgentError as exc:
                log.warning("Could not cancel handed-off agent %s: %s", agent_id, exc)
            log.info("Agent %s handed off to GitHub -> %s", agent_id, pr_url)
            return True

        if status == self.wire.STATUS_FINISHED:
            # Runtime must not return this; a success with no PR is a failed run.
            status = self.wire.STATUS_ERROR

        changed = status != run["status"]
        if changed:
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

        if status == self.wire.STATUS_ERROR:
            try:
                self.runtime.cancel(agent_id)
            except AgentError as exc:
                log.warning("Could not cancel failed agent %s: %s", agent_id, exc)

        self.redis.xadd(
            self.wire.CLOUDFINISHED_STREAM,
            self.wire.cloudfinished_fields(
                agent_id=agent_id,
                order_id=run["order_id"],
                status=status,
            ),
        )
        if status == self.wire.STATUS_CANCELLED:
            self._write_status(run, LABEL_AGENT_READY)
        else:
            detail = str(getattr(state, "detail", "") or "")
            lead = (
                "could not start"
                if status == self.wire.STATUS_STARTUP_ERROR
                else "run failed"
            )
            reason = f"{lead}: {detail}" if detail else lead
            self._write_status(run, LABEL_AGENT_FAILED, reason=reason)
        log.info("Agent %s %s", agent_id, status)
        return True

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
            log.debug("Could not read %s for the transcript", agent_id, exc_info=True)
            return True
        if not raw:
            return True
        try:
            run = self.wire.parse_cloudrun(raw)
        except ValueError:
            return True
        if run["pr_url"]:
            return False
        return run["status"] == self.wire.STATUS_RUNNING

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
                log.warning("Could not follow %s: %s", agent_id, exc)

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
                log.warning("Unusable %s: %s", key, exc)
                continue
            if run["status"] in self.wire.TERMINAL_STATUSES or run["pr_url"]:
                continue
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
        by_order: dict[str, dict[str, str]] = {}
        entries = self.redis.xrevrange(self.wire.CLOUDFINISHED_STREAM, count=200)
        for _entry_id, fields in entries or []:
            try:
                parsed = self.wire.parse_cloudfinished(fields)
            except ValueError:
                continue
            by_order.setdefault(parsed["order_id"], parsed)
        return by_order

    def settled_order(self, order_id: str) -> Optional[dict[str, str]]:
        """The newest CLOUDFINISHED for this order, if it already has one."""
        return self._finished_by_order().get(order_id)

    def reject(self, order_id: str) -> bool:
        """Refuse an order. Unlaunched orders finish as cancelled with no agent."""
        order_id = str(order_id or "").strip()
        if not order_id:
            return False
        if self.settled_order(order_id) is not None:
            return False
        agent_id = self.run_for_order(order_id)
        if agent_id:
            return self.cancel(agent_id)
        self.redis.xadd(
            self.wire.CLOUDFINISHED_STREAM,
            self.wire.cloudfinished_fields(
                order_id=order_id, status=self.wire.STATUS_CANCELLED
            ),
        )
        self._write_status(self._order_source(order_id), LABEL_AGENT_READY)
        log.info("Order %s rejected", order_id)
        return True

    def cancel(self, agent_id: str) -> bool:
        key = self.wire.cloudrun_key(agent_id)
        if not self.redis.exists(key):
            return False
        try:
            self.runtime.cancel(agent_id)
        except AgentError as exc:
            log.warning("Could not cancel %s: %s", agent_id, exc)
            return False
        run = self.wire.parse_cloudrun(self.redis.hgetall(key))
        self.redis.hset(key, "status", self.wire.STATUS_CANCELLED)
        self.redis.xadd(
            self.wire.CLOUDFINISHED_STREAM,
            self.wire.cloudfinished_fields(
                agent_id=agent_id,
                order_id=run["order_id"],
                status=self.wire.STATUS_CANCELLED,
            ),
        )
        if not run.get("pr_url"):
            self._write_status(run, LABEL_AGENT_READY)
        return True

    # --- issue labels ---

    def _github_ready(self) -> bool:
        return self.github is not None or bool(resolve_github_token())

    def _claim_ticket(self, order: dict[str, Any], work_key: str = "") -> dict[str, Any]:
        """Take the ticket out of the dispatcher queue before the VM exists.

        A real issue becomes ``dispatched`` and the launch prompt gains a
        ``Closes #N`` line as a fallback. The pull-request body patch is the
        mechanism. A pull number (AutoIntegrate) is not a ticket. ``work_key``
        receives ``issue_claim`` so the other factory's sweep leaves the
        ticket alone until launch finishes or the deadline passes.
        """
        ticket = self._ticket(order)
        if ticket is None:
            return order
        self._hold_issue(work_key)
        _owner, _repo, number = ticket
        self._write_status(order, LABEL_DISPATCHED)
        line = f"Closes #{number}"
        instructions = str(order.get("instructions") or "")
        if line in instructions:
            return order
        return {**order, "instructions": instructions.rstrip() + f"\n\n{line}\n"}

    def _ticket(self, source: Mapping[str, Any]) -> Optional[tuple[str, str, int]]:
        """``(owner, repo, number)`` when this map names a GitHub issue."""
        if not self._github_ready():
            return None
        raw = str(source.get("issue") or "").strip().lstrip("#")
        if not raw.isdigit():
            return None
        number = int(raw)
        owner_repo = self._owner_repo(source)
        if owner_repo is None:
            return None
        owner, repo = owner_repo
        key = (owner, repo, number)
        kind = self._ticket_kind.get(key)
        if kind is None:
            kind = github_issue_kind(owner, repo, number, api=self.github)
            if not kind:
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

    def _write_status(
        self, source: Mapping[str, Any], status: str, *, reason: str = ""
    ) -> bool:
        ticket = self._ticket(source)
        if ticket is None:
            return False
        owner, repo, number = ticket
        ok, err = issue_status(
            owner, repo, number, status, reason=reason, api=self.github
        )
        if not ok:
            log.warning("Could not mark issue #%s %s: %s", number, status, err)
            return False
        return True

    def _link_pull_request(self, run: Mapping[str, Any], pr_url: str) -> None:
        ticket = self._ticket(run)
        if ticket is None:
            return
        owner, repo, number = ticket
        if parse_github_repo(pr_url) != (owner, repo):
            log.warning("PR %s is not in %s/%s", pr_url, owner, repo)
            return
        match = _PR_NUMBER.search(pr_url or "")
        if not match:
            return
        ok, err = link_pr_to_issue(
            owner, repo, int(match.group(1)), number, api=self.github
        )
        if not ok:
            log.warning("Could not link PR %s to issue #%s: %s", pr_url, number, err)

    def _order_source(self, order_id: str) -> dict[str, str]:
        try:
            return work_wire.load_work(self.redis, work_wire.work_key(order_id))
        except (ValueError, AttributeError):
            return {}

    def sweep_stale_issues(self, *, force: bool = False) -> int:
        """Reset dispatched / in-progress tickets no run is still responsible for.

        A crash can skip every transition above. A live ``CLOUDRUN`` or
        ``REMOTERUN`` for the same owner, repo, and issue, a pending order
        for that pair, an open pull request that names the issue, or a fresh
        ``issue_claim`` on the WORK hash is left alone. The rest become
        ``agent-failed`` with the comment "lost track of run".
        """
        now = time.monotonic()
        if not force and now < self._next_sweep:
            return 0
        if not force:
            self._next_sweep = now + SWEEP_INTERVAL_SEC
        if not self._github_ready():
            return 0
        runs = self._all_runs()
        reset = 0
        for owner, repo in self._watched_repos(runs):
            reset += self._sweep_repo(owner, repo, runs)
        return reset

    def _sweep_repo(
        self, owner: str, repo: str, runs: list[tuple[str, dict[str, str]]]
    ) -> int:
        ok, pulls, err = list_open_pr_texts(owner, repo, api=self.github)
        if not ok:
            log.warning("Sweep skipped %s/%s: %s", owner, repo, err)
            return 0
        closing: set[int] = set()
        open_prs: set[int] = set()
        for pr_number, text in pulls:
            open_prs.add(pr_number)
            closing.update(closing_issue_numbers(text))
        held = self._held_issue_numbers(owner, repo)
        reset = 0
        for label in _STALE_LABELS:
            listed, issues, list_err = list_labeled_issues(
                owner, repo, label, api=self.github
            )
            if not listed:
                log.warning("Sweep skipped %s on %s/%s: %s", label, owner, repo, list_err)
                continue
            for issue in issues:
                if self._issue_is_accounted_for(
                    owner, repo, issue.number, runs, closing, open_prs, held
                ):
                    continue
                wrote = self._write_status(
                    {"issue": str(issue.number), "repo": f"{owner}/{repo}"},
                    LABEL_AGENT_FAILED,
                    reason="lost track of run",
                )
                if wrote:
                    reset += 1
        return reset

    def _issue_is_accounted_for(
        self,
        owner: str,
        repo: str,
        number: int,
        runs: list[tuple[str, dict[str, str]]],
        closing: set[int],
        open_prs: set[int],
        held: set[int],
    ) -> bool:
        if number in closing or number in held:
            return True
        token = str(number)
        wanted = (owner, repo)
        for _key, fields in self._pending:
            if str(fields.get("issue") or "").strip().lstrip("#") != token:
                continue
            if self._owner_repo(fields) == wanted:
                return True
        for _agent_id, run in runs:
            if str(run.get("issue") or "").strip().lstrip("#") != token:
                continue
            if self._owner_repo(run) != wanted:
                continue
            pr_url = run.get("pr_url") or ""
            match = _PR_NUMBER.search(pr_url)
            same_pr = parse_github_repo(pr_url) == wanted if pr_url else False
            if match and same_pr and int(match.group(1)) in open_prs:
                return True
            if run.get("status") not in self.wire.TERMINAL_STATUSES and not pr_url:
                return True
        return False

    def _hold_issue(self, work_key: str) -> None:
        if not work_key:
            return
        try:
            self.redis.hset(
                work_key, CLAIM_FIELD, str(time.time() + CLAIM_TTL_SEC)
            )
        except Exception:  # noqa: BLE001 - a missed hold must not block launch
            log.debug("Could not hold issue claim on %s", work_key, exc_info=True)

    def _held_issue_numbers(self, owner: str, repo: str) -> set[int]:
        held: set[int] = set()
        now = time.time()
        wanted = (owner, repo)
        try:
            rows = work_wire.list_work(self.redis)
        except Exception:  # noqa: BLE001 - a bad hash must not stop the sweep
            log.debug("Could not list WORK claims while sweeping", exc_info=True)
            return held
        for fields in rows:
            if self._owner_repo(fields) != wanted:
                continue
            try:
                until = float(str(fields.get(CLAIM_FIELD) or ""))
            except ValueError:
                continue
            if until <= now:
                continue
            raw = str(fields.get("issue") or "").strip().lstrip("#")
            if raw.isdigit():
                held.add(int(raw))
        return held

    def _all_runs(self) -> list[tuple[str, dict[str, str]]]:
        """Live hashes from both factories. Each sweep must see the other."""
        from megadesk_contracts.wire import cloud as cloud_wire
        from megadesk_contracts.wire import remote as remote_wire

        out: list[tuple[str, dict[str, str]]] = []
        for module in (cloud_wire, remote_wire):
            for key in self.redis.scan_iter(
                match=f"{module.CLOUDRUN_PREFIX}*", count=100
            ):
                try:
                    run = module.parse_cloudrun(self.redis.hgetall(key))
                except ValueError:
                    continue
                out.append((module.agent_id_from_key(key), run))
        return out

    def _watched_repos(
        self, runs: list[tuple[str, dict[str, str]]]
    ) -> list[tuple[str, str]]:
        seen: list[tuple[str, str]] = []

        def add(source: Mapping[str, Any]) -> None:
            parsed = self._owner_repo(source)
            if parsed and parsed not in seen:
                seen.append(parsed)

        for _agent_id, run in runs:
            add(run)
        try:
            for fields in work_wire.list_work(self.redis):
                add(fields)
        except Exception:  # noqa: BLE001 - a bad hash must not stop the sweep
            log.debug("Could not list WORK while sweeping", exc_info=True)
        for _key, fields in self._pending:
            add(fields)
        return seen

    # --- loop ---

    def poll_once(self) -> int:
        changed = self.poll_orders() + self.poll_runs()
        self.sweep_stale_issues()
        return changed

    def run_forever(self) -> None:
        log.info(
            "%s up: listening on %s (WORK hashes are the contract)",
            type(self).__name__,
            work_wire.work_channel(self.sink_id) if self.sink_id else "(no sink)",
        )
        from megadesk_contracts import node_should_stop

        try:
            while not node_should_stop():
                try:
                    self.poll_once()
                    time.sleep(self.poll_interval)
                except KeyboardInterrupt:
                    log.info("Interrupted; shutting down")
                    return
                except Exception:  # noqa: BLE001 - a long-lived BE outlives Redis restarts
                    log.exception("Poll failed; retrying in %.1fs", RECONNECT_WAIT_SEC)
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


def _sink_id_from_env() -> str:
    params = parameters_from_env()
    member = str(params.get("MEMBER_ID") or "").strip()
    if member:
        return member
    unique = str(os.environ.get("MEGADESK_UNIQUE_ID") or "").strip()
    return unique


def main() -> None:
    CloudFactoryManager().run_forever()


if __name__ == "__main__":
    main()
