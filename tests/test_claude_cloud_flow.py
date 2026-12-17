"""ClaudeCloudManager: the real ``CloudFactoryManager`` loop over a fake Managed Agents client.

Redis is real (the fenced test server); the Anthropic client and GitHub are
fakes. Shows the factory contract holding for the Claude back-end: one session
per order, ``CLAUDECLOUDRUN`` while it runs, ``CLOUDSETTLED`` / ``CLOUDFINISHED``
after, nothing sent once an order is settled, and no second session for an
order whose launch is in doubt.
"""

from __future__ import annotations

from typing import Any

import pytest
from claude_cloud_fakes import FakeGitHub, FakeManagedAgents, api_error, timeout_error
from conftest import TEST_INPUT_ID
from samdesk_contracts.wire import claude_cloud as wire
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import work as work_wire

REPO = "acme/widgets"
REPO_URL = f"https://github.com/{REPO}"
CONFIG = {
    "agent_id": "agent_001",
    "agent_version": "3",
    "environment_id": "env_001",
    "vault_id": "vlt_001",
    "model": "claude-sonnet-5-5",
    "updated_at": "1",
}
TOKEN = "ghp_" + "d" * 36


class Stack:
    """A manager, its runtime, the fake client and the fake GitHub."""

    def __init__(self, redis_client: Any, client: FakeManagedAgents | None = None) -> None:
        self.redis = redis_client
        self.client = client or FakeManagedAgents()
        self.github = FakeGitHub()
        self.manager = self.new_manager()

    def new_manager(self):
        from ClaudeCloudManager.manager import ClaudeCloudManager

        manager = ClaudeCloudManager(
            redis=self.redis,
            input_id=TEST_INPUT_ID,
            run_poll_interval=0.0,
            retry_delay=0.0,
            github=self.github,
            budget_usd="",
        )
        # The manager builds its own runtime (config, GitHub and the account-error
        # sink wired to it). Only the network edges are swapped for fakes.
        runtime = manager.runtime
        runtime._client = self.client
        runtime._resolve_ref = lambda url, ref: ref or "dev"
        runtime._resolve_pictures = lambda urls, **_kw: (list(urls), [])
        runtime._trace_factory = lambda sid, **_h: _NullTrace()
        runtime._github_token = lambda: TOKEN
        runtime._sleep = lambda _s: None
        runtime.follow_traces = False
        manager.launch_recovery_check_sec = 0.0
        manager.ensure_listen()
        return manager

    def order(self, **extra: Any) -> str:
        order_id = work_wire.new_order_id()
        contract = {
            "order_id": order_id,
            "repo_url": REPO_URL,
            "title": "Document the frame pump reset",
            "instructions": "Explain in the README why the frame pump needs a reset.",
            "who": "anthropic:claude-sonnet-5-5",
            **extra,
        }
        work_wire.dispatch_work(self.redis, TEST_INPUT_ID, contract)
        return order_id

    def settled(self, order_id: str) -> dict[str, str]:
        return self.redis.hgetall(cloud_wire.cloudsettled_key(order_id))

    def stream(self) -> list[dict[str, str]]:
        return [fields for _id, fields in self.redis.xrange(cloud_wire.CLOUDFINISHED_STREAM)]

    def sends(self) -> int:
        return self.client.count("sessions.events.send")


class _NullTrace:
    def write(self, *_a: Any, **_k: Any) -> None: ...

    def log(self, *_a: Any, **_k: Any) -> None: ...


@pytest.fixture
def stack(redis_client) -> Stack:
    redis_client.hset(wire.CLAUDECLOUD_CONFIG_KEY, mapping=CONFIG)
    return Stack(redis_client)


def branch_of(stack: Stack, session_id: str = "sesn_001") -> str:
    return stack.client.sessions[session_id].metadata["branch"]


# --- launch -------------------------------------------------------------------


def test_an_order_launches_one_session_and_registers_it(stack: Stack) -> None:
    order_id = stack.order(issue="42")

    assert stack.manager.poll_orders() == 1

    assert stack.client.count("sessions.create") == 1
    assert stack.client.count("agents.create") == 0
    run = wire.parse_cloudrun(stack.redis.hgetall("CLAUDECLOUDRUN:sesn_001"))
    assert run["order_id"] == order_id and run["status"] == "running"
    assert run["run_id"] == "sesn_001" and run["issue"] == "42" and run["repo"] == REPO
    assert not list(stack.redis.scan_iter(match="CLOUDRUN:*")), "other boards do not see it"
    assert not stack.redis.exists(cloud_wire.cloudlaunching_key(order_id)), "the mark is cleared"
    assert stack.manager.run_for_order(order_id) == "sesn_001"


def test_a_redelivered_order_never_launches_a_second_session(stack: Stack) -> None:
    order_id = stack.order()
    stack.manager.poll_orders()
    fields = work_wire.load_work(stack.redis, work_wire.work_key(order_id))

    assert stack.manager.handle_order("again", fields) is False
    assert stack.client.count("sessions.create") == 1


# --- finishing ----------------------------------------------------------------


def test_finished_means_idle_end_turn_and_a_pull_request_and_then_nothing_is_sent(stack: Stack) -> None:
    order_id = stack.order()
    stack.manager.poll_orders()
    url = stack.github.add_pull("acme", "widgets", branch_of(stack), 5)

    assert stack.manager.poll_runs(force=True) == 0, "still running: nothing to settle"
    assert stack.settled(order_id) == {}

    stack.client.go_idle("sesn_001", "end_turn")
    assert stack.manager.poll_runs(force=True) == 1

    row = stack.settled(order_id)
    assert row["status"] == "finished" and row["pr_url"] == url and row["agent_id"] == "sesn_001"
    assert not stack.redis.exists("CLAUDECLOUDRUN:sesn_001")
    assert stack.stream() == [], "a handoff writes the durable row only, not the stream"
    # Settled: further passes, including the post-handoff watch, send nothing.
    for _ in range(3):
        for key in list(stack.redis.scan_iter(match="CLAUDECLOUDRUNWATCH:*")):
            stack.manager._watch_next.clear()
        stack.manager.poll_runs(force=True)
    assert stack.sends() == 0
    assert stack.client.interrupts == []


def test_finished_without_a_pull_request_is_an_error(stack: Stack) -> None:
    order_id = stack.order()
    stack.manager.poll_orders()
    stack.client.go_idle("sesn_001", "end_turn")

    assert stack.manager.poll_runs(force=True) == 1

    assert stack.settled(order_id)["status"] == "error"
    assert [e["status"] for e in stack.stream()] == ["error"]
    assert not stack.redis.exists("CLAUDECLOUDRUN:sesn_001")
    assert stack.sends() == 0, "an idle session is not touched"


def test_a_fix_order_pushes_to_its_branch_and_keeps_its_existing_pull(stack: Stack) -> None:
    order_id = stack.order(ref="samdesk/issue-7-aaaa1111", fixes_pr="9", issue="9")
    stack.manager.poll_orders()
    session = stack.client.sessions["sesn_001"]
    assert session.create_kwargs["resources"][0]["checkout"]["name"] == "samdesk/issue-7-aaaa1111"
    assert "create_pull_request" not in session.create_kwargs["initial_events"][0]["content"][0]["text"]

    stack.github.shas["samdesk/issue-7-aaaa1111"] = "sha1"  # the agent pushed
    stack.client.go_idle("sesn_001", "end_turn")
    assert stack.manager.poll_runs(force=True) == 1

    run = stack.redis.hgetall("CLAUDECLOUDRUN:sesn_001")
    assert run["pr_url"] == f"{REPO_URL}/pull/9", "the fix is on the pull it was ordered against"
    assert stack.settled(order_id) == {}, "a fix leaves the order with its pull; no new outcome"
    assert run["fixes_pr"] == "9"
    assert stack.sends() == 0


def test_budget_reached_settles_as_an_error_without_sending_anything(stack: Stack) -> None:
    order_id = stack.order()
    stack.manager.poll_orders()
    stack.client.go_idle("sesn_001", "budget_reached")

    assert stack.manager.poll_runs(force=True) == 1

    assert stack.settled(order_id)["status"] == "error"
    assert stack.sends() == 0
    assert not stack.redis.exists("CLAUDECLOUDRUN:sesn_001")


def test_requires_action_settles_as_an_error_and_interrupts_once(stack: Stack) -> None:
    order_id = stack.order()
    stack.manager.poll_orders()
    stack.client.go_idle("sesn_001", "requires_action")

    assert stack.manager.poll_runs(force=True) == 1

    assert stack.settled(order_id)["status"] == "error"
    assert stack.client.interrupts == ["sesn_001"]


def test_a_terminated_session_settles_as_an_error(stack: Stack) -> None:
    order_id = stack.order()
    stack.manager.poll_orders()
    stack.client.terminate("sesn_001", "sandbox failed")

    assert stack.manager.poll_runs(force=True) == 1
    assert stack.settled(order_id)["status"] == "error"
    assert stack.sends() == 0


# --- cancel -------------------------------------------------------------------


def test_abort_interrupts_a_running_session_and_confirms_idle_before_settling(stack: Stack) -> None:
    order_id = stack.order()
    stack.manager.poll_orders()

    assert stack.manager.cancel("sesn_001") is True

    assert stack.client.interrupts == ["sesn_001"]
    assert stack.client.sessions["sesn_001"].status == "idle"
    assert stack.settled(order_id)["status"] == "error"
    assert not stack.redis.exists("CLAUDECLOUDRUN:sesn_001")
    assert not [n for n in stack.client.names() if n.endswith(("archive", "delete"))]


def test_abort_that_does_not_land_leaves_the_order_running(stack: Stack) -> None:
    order_id = stack.order()
    stack.manager.poll_orders()
    stack.client.interrupt_works = False

    assert stack.manager.cancel("sesn_001") is False

    assert stack.settled(order_id) == {}
    assert stack.redis.exists("CLAUDECLOUDRUN:sesn_001")


def test_rejecting_a_running_order_cancels_its_session(stack: Stack) -> None:
    order_id = stack.order()
    stack.manager.poll_orders()
    assert stack.manager.reject(order_id) is True
    assert stack.settled(order_id)["status"] == "cancelled"
    assert stack.client.sessions["sesn_001"].status == "idle"


# --- restart ------------------------------------------------------------------


def test_a_restarted_manager_reattaches_by_session_id_and_never_relaunches(stack: Stack) -> None:
    order_id = stack.order()
    stack.manager.poll_orders()
    url = stack.github.add_pull("acme", "widgets", branch_of(stack), 5)
    stack.client.go_idle("sesn_001", "end_turn")

    reborn = stack.new_manager()  # a new process: new runtime, same Redis and Anthropic
    assert reborn.pending_count == 0
    assert reborn.poll_orders() == 0
    assert [sid for sid, _run in reborn.live_runs()] == ["sesn_001"]
    assert reborn.poll_runs(force=True) == 1

    assert stack.settled(order_id)["pr_url"] == url
    assert stack.client.count("sessions.create") == 1


# --- errors: startup vs run ---------------------------------------------------


def test_an_auth_failure_is_a_startup_error_with_no_session_and_no_retry(stack: Stack) -> None:
    order_id = stack.order()
    stack.client.failures["sessions.create"] = api_error(401, "invalid x-api-key")

    stack.manager.poll_orders()
    stack.manager.poll_orders()

    assert stack.settled(order_id)["status"] == "startup_error"
    assert stack.client.count("sessions.create") == 1
    assert not list(stack.redis.scan_iter(match="CLAUDECLOUDRUN:*"))
    assert stack.redis.hget(wire.CLAUDECLOUD_LASTERROR_KEY, "kind") == "auth"


def test_exhausted_credit_is_a_startup_error_that_doctor_can_show(stack: Stack) -> None:
    order_id = stack.order()
    stack.client.failures["sessions.create"] = api_error(
        400, "Your credit balance is too low to access the Anthropic API."
    )

    stack.manager.poll_orders()

    assert stack.settled(order_id)["status"] == "startup_error"
    assert "credit balance" in stack.redis.hget(wire.CLAUDECLOUD_LASTERROR_KEY, "message")


def test_an_unset_up_factory_is_a_startup_error_not_a_crash(redis_client) -> None:
    stack = Stack(redis_client)  # no CLAUDECLOUD:CONFIG
    order_id = stack.order()
    stack.manager.poll_orders()
    assert stack.settled(order_id)["status"] == "startup_error"
    assert stack.client.calls == []


def test_a_rate_limit_is_retried_a_bounded_number_of_times_and_keeps_its_place(stack: Stack) -> None:
    order_id = stack.order()
    stack.client.failures["sessions.create"] = [
        api_error(429, "slow down", headers={"retry-after": "0"}),
        None,
    ]

    assert stack.manager.poll_orders() == 0
    # While it waits, the order is on the persistent line.
    assert stack.redis.lrange(f"CLOUDQUEUE:{TEST_INPUT_ID}", 0, -1) == [order_id]

    assert stack.manager.poll_orders() == 1
    assert stack.client.count("sessions.create") == 2 and len(stack.client.sessions) == 1


def test_endless_rate_limits_give_up_after_the_attempt_limit(stack: Stack) -> None:
    from CloudFactoryManager.manager import MAX_LAUNCH_ATTEMPTS

    order_id = stack.order()
    stack.client.failures["sessions.create"] = [
        api_error(429, "slow down", headers={"retry-after": "0"}) for _ in range(10)
    ]
    for _ in range(MAX_LAUNCH_ATTEMPTS + 2):
        stack.manager.poll_orders()
    assert stack.client.count("sessions.create") == MAX_LAUNCH_ATTEMPTS
    assert stack.settled(order_id)["status"] == "startup_error"


def test_a_held_order_survives_a_restart_on_the_shared_persistent_queue(stack: Stack) -> None:
    order_id = stack.order()
    stack.client.failures["sessions.create"] = [
        api_error(429, "slow down", headers={"retry-after": "0"}),
        None,
    ]
    stack.manager.poll_orders()
    assert stack.client.count("sessions.create") == 1

    reborn = stack.new_manager()
    assert reborn.poll_orders() == 1

    assert stack.client.count("sessions.create") == 2
    assert reborn.run_for_order(order_id) == "sesn_001"


def test_a_create_that_timed_out_but_started_is_adopted_and_opens_no_second_session(stack: Stack) -> None:
    order_id = stack.order()
    stack.client.create_creates_before_failing = True

    assert stack.manager.poll_orders() == 1

    assert stack.client.count("sessions.create") == 1 and len(stack.client.sessions) == 1
    assert stack.manager.run_for_order(order_id) == "sesn_001"


def test_a_create_that_may_have_started_is_never_launched_again(stack: Stack) -> None:
    from ClaudeCloudManager.runtime import LaunchOutcomeUnknown

    order_id = stack.order()
    stack.client.failures["sessions.create"] = timeout_error()

    with pytest.raises(LaunchOutcomeUnknown):
        stack.manager.poll_orders()
    # The mark outlives the failed pass. The order waits (and looks again) for the
    # recovery window; only after it is the order filed as failed.
    assert stack.redis.exists(cloud_wire.cloudlaunching_key(order_id))
    stack.manager.poll_orders()
    assert stack.settled(order_id) == {} and stack.manager.pending_count == 1
    stack.manager.launch_recovery_sec = 0.0
    stack.manager.poll_orders()
    reborn = stack.new_manager()
    reborn.poll_orders()

    assert stack.client.count("sessions.create") == 1
    assert stack.settled(order_id)["status"] == "error"
    assert stack.settled(order_id)["agent_id"] == "launch-unknown"
    assert not stack.client.sessions


# --- the contract -------------------------------------------------------------


def test_the_run_key_and_config_wire_helpers() -> None:
    assert wire.claudecloudrun_key("sesn_1") == "CLAUDECLOUDRUN:sesn_1"
    assert wire.session_id_from_key("CLAUDECLOUDRUN:sesn_1") == "sesn_1"
    assert wire.cloudrun_key is wire.claudecloudrun_key
    assert wire.CLOUDRUN_PREFIX == "CLAUDECLOUDRUN:"
    with pytest.raises(ValueError):
        wire.session_id_from_key("CLOUDRUN:bc-1")
    fields = wire.claudecloud_config_fields(
        agent_id="agent_1", agent_version=4, environment_id="env_1", vault_id="vlt_1", model="m"
    )
    assert wire.parse_claudecloud_config(fields)["agent_version"] == "4"
    assert wire.missing_config({"agent_id": "a"}) == ["agent_version", "environment_id"]
    with pytest.raises(ValueError):
        wire.claudecloud_config_fields(agent_id="a", agent_version="x", environment_id="e")


def test_a_claude_session_holds_its_ticket_for_the_dispatchers(stack: Stack) -> None:
    from samdesk_contracts.wire import claims

    stack.order(issue="42")
    stack.manager.poll_orders()

    held = claims.issue_claims(stack.redis, "acme", "widgets", set())

    assert held[42][0] == claims.CLAIMED


# --- review fixes (#567): a launch whose outcome is in doubt ------------------------


def test_a_session_that_only_shows_up_later_is_adopted_on_a_later_pass(stack: Stack) -> None:
    from ClaudeCloudManager.runtime import LaunchOutcomeUnknown

    order_id = stack.order()
    stack.client.create_creates_before_failing = True  # accepted, then the call times out
    stack.client.list_hides = 2  # and the server does not list it yet

    with pytest.raises(LaunchOutcomeUnknown):
        stack.manager.poll_orders()
    assert stack.manager.poll_orders() == 0  # still hidden: the order waits
    assert stack.settled(order_id) == {} and stack.manager.pending_count == 1

    stack.manager.poll_orders()  # visible now: adopted
    assert stack.manager.run_for_order(order_id) == "sesn_001"
    assert not stack.redis.exists(cloud_wire.cloudlaunching_key(order_id))
    assert stack.client.count("sessions.create") == 1 and len(stack.client.sessions) == 1
    assert stack.manager.pending_count == 0

    # And it is followed like any other session.
    url = stack.github.add_pull("acme", "widgets", branch_of(stack), 5)
    stack.client.go_idle("sesn_001", "end_turn")
    assert stack.manager.poll_runs(force=True) == 1
    assert stack.settled(order_id)["pr_url"] == url


def test_a_crash_between_create_and_the_run_hash_is_recovered_by_lookup(stack: Stack) -> None:
    order_id = stack.order(issue="42")
    original = stack.manager._store_run
    calls = {"n": 0}

    def crash_once(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("process died")
        return original(*args, **kwargs)

    stack.manager._store_run = crash_once
    with pytest.raises(RuntimeError):
        stack.manager.poll_orders()
    assert stack.client.count("sessions.create") == 1
    assert not list(stack.redis.scan_iter(match="CLAUDECLOUDRUN:*")), "the crash left no run hash"

    reborn = stack.new_manager()  # a restart recovers the order from the persistent line
    reborn.poll_orders()

    assert reborn.run_for_order(order_id) == "sesn_001"
    run = stack.redis.hgetall("CLAUDECLOUDRUN:sesn_001")
    assert run["issue"] == "42" and run["status"] == "running"
    assert stack.client.count("sessions.create") == 1 and stack.settled(order_id) == {}


def test_an_order_whose_session_never_turns_up_is_filed_failed_after_the_window(stack: Stack) -> None:
    order_id = stack.order()
    stack.client.failures["sessions.create"] = timeout_error()
    stack.client.list_hides = 10_000
    from ClaudeCloudManager.runtime import LaunchOutcomeUnknown

    with pytest.raises(LaunchOutcomeUnknown):
        stack.manager.poll_orders()
    for _ in range(3):
        stack.manager.poll_orders()
    assert stack.settled(order_id) == {}
    stack.manager.launch_recovery_sec = 0.0
    stack.manager.poll_orders()
    assert stack.settled(order_id)["agent_id"] == "launch-unknown"
    assert stack.client.count("sessions.create") == 1


def test_a_token_rotation_updates_the_vault_before_the_next_session(stack: Stack) -> None:
    stack.client.beta.vaults.credentials.create(
        "vlt_001",
        auth={"type": "static_bearer", "mcp_server_url": "https://api.githubcopilot.com/mcp/", "token": "old"},
    )
    stack.order()
    stack.manager.poll_orders()
    assert stack.client.credentials["vlt_001"][0].token == TOKEN
    assert stack.redis.hget(wire.CLAUDECLOUD_CONFIG_KEY, "token_hash") == wire.token_digest(TOKEN)
    stack.order()
    stack.manager.poll_orders()
    assert stack.client.count("vaults.credentials.update") == 1


def test_a_ref_alone_is_a_base_not_a_fix_for_the_loop(stack: Stack) -> None:
    order_id = stack.order(ref="develop", issue="42")
    stack.manager.poll_orders()
    url = stack.github.add_pull("acme", "widgets", branch_of(stack), 5)
    stack.client.go_idle("sesn_001", "end_turn")
    assert stack.manager.poll_runs(force=True) == 1
    assert stack.settled(order_id)["status"] == "finished" and stack.settled(order_id)["pr_url"] == url
