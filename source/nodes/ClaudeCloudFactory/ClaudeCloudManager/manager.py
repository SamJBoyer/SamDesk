"""WORK in, a Managed Agents session, a PR out.

The loop is ``CloudFactoryManager``'s, unchanged: the persistent
``CLOUDQUEUE`` / ``CLOUDQUEUEMETA`` line, the ``CLOUDLAUNCHING`` mark that
keeps an unconfirmed launch from ever being repeated, settled-row claims, the
handoff-then-stop sequence, and ``CLOUDSETTLED`` / ``CLOUDFINISHED``. What
changes is the registry (``CLAUDECLOUDRUN:<session_id>``, ``wire.claude_cloud``)
and the runtime (``ClaudeCloudFactory``), exactly as ``CloudRemoteManager``
swaps in ``REMOTERUN`` and its own runtime.

Parameter ``BUDGET_USD`` (blank = no cap) is read once from the graph's
parameters and becomes the session's hard dollar budget.
"""

from __future__ import annotations

import time
from typing import Any, Mapping, Optional

from CloudFactoryManager.manager import CloudFactoryManager
from samdesk_contracts import parameters_from_env
from samdesk_contracts.wire import claude_cloud as claude_wire
from samdesk_contracts.wire import work as work_wire

# A launch that left its ``CLOUDLAUNCHING`` mark without a run is looked up again on
# later passes for this long before the order is filed as launch-unknown.
LAUNCH_RECOVERY_SEC = 600.0
LAUNCH_RECOVERY_CHECK_SEC = 15.0


class ClaudeCloudManager(CloudFactoryManager):
    """Turn orders into Managed Agents sessions, and sessions into PR links."""

    def __init__(self, *, budget_usd: Optional[str] = None, **kwargs: Any) -> None:
        kwargs.setdefault("group", "ClaudeCloudFactory")
        super().__init__(**kwargs)
        self.wire = claude_wire
        if budget_usd is None:
            budget_usd = str(parameters_from_env().get("BUDGET_USD") or "")
        self.budget_usd = str(budget_usd or "").strip()
        self.launch_recovery_sec = LAUNCH_RECOVERY_SEC
        self.launch_recovery_check_sec = LAUNCH_RECOVERY_CHECK_SEC
        self._recovery_next: dict[str, float] = {}

    @property
    def runtime(self) -> Any:
        if self._runtime is None:
            from ClaudeCloudManager.runtime import ClaudeCloudFactory

            self._runtime = ClaudeCloudFactory(
                config=self.stored_config,
                github=self.github,
                budget_usd=self.budget_usd,
                on_account_error=self.record_account_error,
                on_run_error=self.record_run_reason,
                cursor_store=(self.trace_cursor, self.set_trace_cursor),
                on_token_synced=self.record_token_hash,
            )
        return self._runtime

    def stored_config(self) -> dict[str, str]:
        """``CLAUDECLOUD:CONFIG``, read at each launch so a later ``setup`` takes effect."""
        return claude_wire.parse_claudecloud_config(
            self.redis.hgetall(claude_wire.CLAUDECLOUD_CONFIG_KEY)
        )

    def trace_cursor(self, session_id: str) -> str:
        return str(self.redis.hget(claude_wire.cloudrun_key(session_id), "trace_cursor") or "")

    def set_trace_cursor(self, session_id: str, event_id: str) -> None:
        """Last event written to the trace, on the run hash (only while it exists)."""
        key = claude_wire.cloudrun_key(session_id)
        if self.redis.exists(key):
            self.redis.hset(key, mapping={"trace_cursor": event_id})

    def record_token_hash(self, digest: str) -> None:
        self.redis.hset(claude_wire.CLAUDECLOUD_CONFIG_KEY, mapping={"token_hash": digest})

    def _fixes_existing_branch(self, run: Mapping[str, Any]) -> bool:
        """A fix is an order that names its pull. A ``ref`` alone is only a base here."""
        return bool(str(run.get(work_wire.FIXES_PR_FIELD) or "").strip().lstrip("#"))

    def _launch_outcome_unknown(self, order: Mapping[str, Any]) -> bool:
        """A launch mark with no run: look for the session before giving up on the order.

        ``sessions.create`` may have been accepted after the call timed out, or
        this process may have died between create and the run hash. Anthropic can
        show the session a little late, so the lookup (by the ``order_id`` in the
        session metadata) repeats on later passes for ``launch_recovery_sec``.
        Found: adopt it and follow it as usual. Never created again. Only after
        the window is the order filed as launch-unknown.
        """
        order_id = str(order["order_id"])
        mark = claude_wire.cloudlaunching_key(order_id)
        started = self.redis.hget(mark, "started")
        if started is None:
            return False
        try:
            began = float(started)
        except ValueError:
            began = 0.0
        if time.time() - began >= self.launch_recovery_sec:
            self._recovery_next.pop(order_id, None)
            return super()._launch_outcome_unknown(order)
        # Hold the order on the line while it waits.
        self._attempts[order_id] = max(1, self._attempts.get(order_id, 0))
        if time.monotonic() < self._recovery_next.get(order_id, 0.0):
            return True
        self._recovery_next[order_id] = time.monotonic() + self.launch_recovery_check_sec
        try:
            session = self.runtime.find_session(order, since=began)
        except Exception as exc:  # noqa: BLE001
            self.log.warning("Order %s: could not look for its session yet: %s", order_id, exc)
            return True
        if session is None:
            self.log.warning(
                "Order %s: no session found yet for its unconfirmed launch; will look again", order_id
            )
            return True
        session_id = str(session.id)
        meta = dict(getattr(session, "metadata", None) or {})
        adopted = dict(order)
        if meta.get("fixes_pr"):
            adopted[work_wire.FIXES_PR_FIELD] = meta["fixes_pr"]
        self._store_run(adopted, session_id, session_id, status=self.wire.STATUS_RUNNING)
        self._clear_launching(order_id)
        self._forget_retry(order_id)
        self._recovery_next.pop(order_id, None)
        self.log.warning(
            "Order %s: adopted session %s found after an unconfirmed launch", order_id, session_id
        )
        return True

    def record_run_reason(self, session_id: str, reason: str) -> None:
        """Why a followed session failed, by order id, for the board. Expires."""
        order_id = str(self.redis.hget(claude_wire.cloudrun_key(session_id), "order_id") or "")
        if not order_id:
            return
        key = claude_wire.claudecloud_reason_key(order_id)
        self.redis.hset(
            key,
            mapping={"reason": reason[:300], "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())},
        )
        self.redis.expire(key, claude_wire.REASON_TTL_SEC)

    def record_account_error(self, kind: str, message: str) -> None:
        """Remember an auth or credit fault for ``doctor``. Overwrites the last one."""
        self.redis.hset(
            claude_wire.CLAUDECLOUD_LASTERROR_KEY,
            mapping={
                "kind": kind,
                "message": message[:500],
                "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            },
        )


def main() -> None:
    ClaudeCloudManager().run_forever()


if __name__ == "__main__":
    main()
