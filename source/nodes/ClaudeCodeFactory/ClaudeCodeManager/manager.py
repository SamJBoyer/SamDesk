"""WORK in, a Claude Code run on agent-host, a PR out.

The same loop as CursorCloudFactory (``CloudFactoryManager``), with the runtime
swapped through its ``runtime=`` seam and the wire aliased to ``wire.claude_code``
(``CLAUDECODERUN`` for live runs, ``CLAUDECODEQUEUE`` for the held line), the way
``CloudRemoteManager`` does it for machines. Everything that matters for safety
is inherited: the persistent held line and its retry state, the
``CLOUDLAUNCHING`` mark, settled-row claims, the stop-then-record handoff.

What this class adds:

* ``MAX_AGENTS`` (default 1, at most the runner's 4 slots): an order launches only
  when it is the oldest waiting and this member has fewer than ``MAX_AGENTS`` live
  runs. The rest stay queued, first in first out, and the line survives a restart
  (``CLAUDECODEQUEUE``).
* ``CLAUDECODERUN`` carries the pid, the branch and the events offset, kept there by
  the runtime (``bind_store``).
* A reason with every failure: the ``detail`` of the runtime's answer rides on the
  ``CLOUDSETTLED`` row (and the stream entry) of an ``error`` or ``startup_error``.

The agent runs in the agent-host container and outlives this process: stopping or
restarting this back-end does not stop it, and the next start follows the run
through ``agent-control`` (``source/contracts/agent-control.md``).
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from samdesk_contracts import parameters_from_env
from samdesk_contracts.wire import claude_code as claude_wire

from CloudFactoryManager.manager import CloudFactoryManager

# A local process: asking costs a file read, so poll faster than a remote agent.
RUN_POLL_INTERVAL_SEC = 2.0
DEFAULT_MAX_AGENTS = 1
# agent-host has this many slot users.
MAX_SLOTS = 4


def _number(raw: Any, default: float, *, minimum: float = 0.0) -> float:
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return value if value > minimum else default


class ClaudeCodeManager(CloudFactoryManager):
    """Turn orders into Claude Code processes, a few at a time."""

    def __init__(
        self,
        *,
        max_agents: Optional[int] = None,
        run_timeout_min: Optional[float] = None,
        max_turns: Optional[int] = None,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("group", "ClaudeCodeFactory")
        kwargs.setdefault("run_poll_interval", RUN_POLL_INTERVAL_SEC)
        super().__init__(**kwargs)
        self.wire = claude_wire
        params = parameters_from_env()
        from ClaudeCodeManager.runtime import DEFAULT_MAX_TURNS, DEFAULT_RUN_TIMEOUT_MIN

        wanted = int(
            max_agents
            if max_agents is not None
            else _number(params.get("MAX_AGENTS"), DEFAULT_MAX_AGENTS, minimum=0.5)
        )
        self.max_agents = max(1, min(wanted, MAX_SLOTS))
        self.run_timeout_min = float(
            run_timeout_min
            if run_timeout_min is not None
            else _number(params.get("RUN_TIMEOUT_MIN"), DEFAULT_RUN_TIMEOUT_MIN)
        )
        self.max_turns = int(
            max_turns
            if max_turns is not None
            else _number(params.get("MAX_TURNS"), DEFAULT_MAX_TURNS, minimum=0.5)
        )
        self._details: dict[str, str] = {}

    @property
    def runtime(self) -> Any:
        if self._runtime is None:
            from ClaudeCodeManager.runtime import ClaudeCodeFactory

            self._runtime = ClaudeCodeFactory(
                max_turns=self.max_turns, run_timeout_min=self.run_timeout_min
            )
        return self._runtime

    # --- the line ---

    def _launch_ready(self, fields: Mapping[str, Any]) -> bool:
        """Oldest first, and only while this member has a free slot.

        A later order never cuts ahead of one that is waiting out a retry. A
        run that has settled (or is handed off) no longer counts.
        """
        if self._pending and fields is not self._pending[0][1]:
            return False
        return self._active() < self.max_agents

    def _active(self) -> int:
        return sum(
            1 for _run_key, run in self.live_runs() if run.get("input_id") == self.input_id
        )

    # --- the registry ---

    def _run_fields(self, order: dict[str, Any], handle: Any) -> dict[str, str]:
        fields = super()._run_fields(order, handle)
        fields["input_id"] = self.input_id
        # Written by the runtime once the process exists. A later write of this
        # row (the launch returning) must not blank them.
        for name in ("pid", "branch"):
            if not fields.get(name):
                fields.pop(name, None)
        return fields

    def _record_extras(self, run_key: str, fields: Mapping[str, str]) -> None:
        self.redis.hset(self.wire.cloudrun_key(run_key), mapping=dict(fields))

    def _recall_extras(self, run_key: str) -> Mapping[str, str]:
        return self.redis.hgetall(self.wire.cloudrun_key(run_key)) or {}

    def _bind_transcripts(self) -> None:
        """Give the runtime the run hash to keep the pid, the events offset and the limit label on."""
        super()._bind_transcripts()
        if getattr(self, "_store_bound", False):
            return
        bind = getattr(self.runtime, "bind_store", None)
        if callable(bind):
            bind(self._recall_extras, self._record_extras)
            self._store_bound = True

    # --- reasons ---

    def _apply_state(self, agent_id: str, run: dict[str, str], state: Any) -> bool:
        order_id = str(run.get("order_id") or "")
        detail = str(getattr(state, "detail", "") or "")
        if order_id and detail:
            self._details[order_id] = detail
        try:
            return super()._apply_state(agent_id, run, state)
        except Exception:  # noqa: BLE001 - one run's trouble must not stop the pass over the others
            self.log.exception("Could not apply the state of %s; it is asked again next poll", agent_id)
            return False
        finally:
            self._details.pop(order_id, None)

    # The base loop only catches ``AgentError``. These are what it does for one run
    # after the runtime answered; any other exception there would end the whole pass
    # and starve every run behind it, so each is contained to its own run.

    def _retry_cancel(self, agent_id: str, run: Mapping[str, Any], *, first: bool = False) -> bool:
        try:
            return super()._retry_cancel(agent_id, run, first=first)
        except Exception:  # noqa: BLE001
            self.log.exception("Could not finish stopping %s; it is asked again next poll", agent_id)
            return False

    def _honor_reject(self, agent_id: str, run: dict) -> bool:
        try:
            return super()._honor_reject(agent_id, run)
        except Exception:  # noqa: BLE001
            self.log.exception("Could not honor the reject of %s", agent_id)
            return False

    def _honor_failure(self, agent_id: str, run: dict) -> bool:
        try:
            return super()._honor_failure(agent_id, run)
        except Exception:  # noqa: BLE001
            self.log.exception("Could not honor the failure of %s", agent_id)
            return False

    def _finish_without_agent(self, order: dict[str, Any], detail: str) -> None:
        order_id = str(order.get("order_id") or "")
        if order_id and detail:
            self._details[order_id] = detail
        try:
            super()._finish_without_agent(order, detail)
        finally:
            self._details.pop(order_id, None)

    def _publish(
        self,
        *,
        order_id: str,
        status: str,
        agent_id: str = "",
        pr_url: str = "",
        stream: bool = True,
    ) -> None:
        """As the base, plus ``detail`` on a failure (never on a ``finished``)."""
        detail = ""
        if status in {self.wire.STATUS_ERROR, self.wire.STATUS_STARTUP_ERROR}:
            detail = self._details.get(order_id, "")
            if not detail and agent_id == "launch-unknown":
                detail = (
                    "launch outcome unknown: a launch started and was never recorded; "
                    "check the workspace and GitHub for a Claude Code run of this order"
                )
        self._finished_cache = None
        self.wire.publish_finished(
            self.redis,
            self.wire.cloudfinished_fields(
                order_id=order_id,
                status=status,
                agent_id=agent_id,
                pr_url=pr_url,
                detail=detail,
            ),
            stream=stream,
        )


def main() -> None:
    ClaudeCodeManager().run_forever()


if __name__ == "__main__":
    main()

