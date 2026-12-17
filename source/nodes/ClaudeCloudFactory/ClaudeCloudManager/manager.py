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
from typing import Any, Optional

from CloudFactoryManager.manager import CloudFactoryManager
from samdesk_contracts import parameters_from_env
from samdesk_contracts.wire import claude_cloud as claude_wire


class ClaudeCloudManager(CloudFactoryManager):
    """Turn orders into Managed Agents sessions, and sessions into PR links."""

    def __init__(self, *, budget_usd: Optional[str] = None, **kwargs: Any) -> None:
        kwargs.setdefault("group", "ClaudeCloudFactory")
        super().__init__(**kwargs)
        self.wire = claude_wire
        if budget_usd is None:
            budget_usd = str(parameters_from_env().get("BUDGET_USD") or "")
        self.budget_usd = str(budget_usd or "").strip()

    @property
    def runtime(self) -> Any:
        if self._runtime is None:
            from ClaudeCloudManager.runtime import ClaudeCloudFactory

            self._runtime = ClaudeCloudFactory(
                config=self.stored_config,
                github=self.github,
                budget_usd=self.budget_usd,
                on_account_error=self.record_account_error,
            )
        return self._runtime

    def stored_config(self) -> dict[str, str]:
        """``CLAUDECLOUD:CONFIG``, read at each launch so a later ``setup`` takes effect."""
        return claude_wire.parse_claudecloud_config(
            self.redis.hgetall(claude_wire.CLAUDECLOUD_CONFIG_KEY)
        )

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
