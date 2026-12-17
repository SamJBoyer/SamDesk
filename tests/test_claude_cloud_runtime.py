"""ClaudeCloudFactory runtime against a fake Managed Agents client (no network, no key).

Covers launch, finish with and without a pull request, a fix order, the budget
stop, ``requires_action``, cancel, reattach after a restart, startup vs run
errors, the trace mapping and the reconnect pattern. The manager loop on top of
it is in ``test_claude_cloud_flow.py``.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import pytest
from claude_cloud_fakes import (
    FakeGitHub,
    FakeManagedAgents,
    api_error,
    ns,
    timeout_error,
)
from samdesk_contracts import AgentRunError, AgentStartupError
from samdesk_contracts.wire import claude_cloud as wire

CONFIG = {
    "agent_id": "agent_001",
    "agent_version": "3",
    "environment_id": "env_001",
    "vault_id": "vlt_001",
    "model": "claude-sonnet-5-5",
    "token_hash": wire.token_digest("ghp_" + "a" * 36),
    "updated_at": "1",
}
ORDER = {
    "order_id": "0123456789abcdef0123456789abcdef",
    "repo_url": "https://github.com/acme/widgets",
    "title": "Document the frame pump reset",
    "instructions": "Explain in the README why the frame pump needs a reset.",
    "issue": "42",
    "graph": "main",
    "model": "anthropic:claude-haiku-5-5",
    "who": "anthropic:claude-haiku-5-5",
    "pictures": [],
}
BRANCH = "samdesk/issue-42-01234567"
TOKEN = "ghp_" + "a" * 36


class FakeTrace:
    def __init__(self, session_id: str, **header: str) -> None:
        self.session_id = session_id
        self.header = header
        self.records: list[tuple[str, dict[str, Any]]] = []
        self.lines: list[str] = []

    def write(self, kind: str, /, **fields: Any) -> None:
        self.records.append((kind, fields))

    def log(self, line: str, *, level: str = "INFO") -> None:
        self.lines.append(line)

    def kinds(self) -> list[str]:
        return [kind for kind, _fields in self.records]


class Rig:
    def __init__(self, *, budget: Any = "", follow: bool = False, token: str = TOKEN) -> None:
        from ClaudeCloudManager.runtime import ClaudeCloudFactory

        self.client = FakeManagedAgents()
        self.github = FakeGitHub()
        self.traces: dict[str, FakeTrace] = {}
        self.account_errors: list[tuple[str, str]] = []
        self.hooked: list[tuple[str, str]] = []
        self.synced: list[str] = []
        self.config = dict(CONFIG)
        self.runtime = ClaudeCloudFactory(
            client=self.client,
            config=lambda: self.config,
            github=self.github,
            resolve_ref=lambda url, ref: ref or "dev",
            resolve_pictures=lambda urls, **_kw: (list(urls), []),
            trace_factory=self._trace,
            github_token=lambda: token,
            budget_usd=budget,
            on_account_error=lambda kind, msg: self.account_errors.append((kind, msg)),
            sleep=lambda _s: None,
            follow_traces=follow,
            on_token_synced=self.synced.append,
        )
        self.runtime.bind_on_agent(lambda sid, rid="": self.hooked.append((sid, rid)))
        self.runtime.linger_sec = 0.2
        self.runtime.stream_retry_sec = 0.05

    def _trace(self, session_id: str, **header: str) -> FakeTrace:
        trace = self.traces.setdefault(session_id, FakeTrace(session_id, **header))
        return trace

    def launch(self, **extra: Any):
        return self.runtime.launch({**ORDER, **extra})

    @property
    def session(self):
        return next(iter(self.client.sessions.values()))


@pytest.fixture
def rig() -> Rig:
    return Rig()


# --- launch -------------------------------------------------------------------


def test_launch_creates_one_pinned_session_with_the_order_as_its_first_event(rig: Rig) -> None:
    handle = rig.launch()

    assert handle.run_key == handle.run_id == "sesn_001"
    assert rig.client.names("agents.") == [], "launch never touches agents"
    assert rig.client.count("sessions.create") == 1
    kw = rig.session.create_kwargs
    assert kw["agent"] == {
        "type": "agent_with_overrides",
        "id": "agent_001",
        "version": 3,
        "model": "claude-haiku-5-5",
    }
    assert kw["environment_id"] == "env_001"
    assert kw["vault_ids"] == ["vlt_001"]
    assert kw["resources"] == [
        {
            "type": "github_repository",
            "url": "https://github.com/acme/widgets",
            "authorization_token": TOKEN,
            "checkout": {"type": "branch", "name": "dev"},
        }
    ]
    assert kw["metadata"] == {
        "order_id": ORDER["order_id"],
        "issue": "42",
        "graph": "main",
        "branch": BRANCH,
        "repo": "acme/widgets",
        "kind": "order",
    }
    assert "budget" not in kw
    [event] = kw["initial_events"]
    assert event["type"] == "user.message"
    text = event["content"][0]["text"]
    assert ORDER["instructions"] in text
    assert f"Create the branch `{BRANCH}` from `dev`" in text
    assert f"git push -u origin {BRANCH}" in text
    assert "create_pull_request" in text and "`Closes #42`" in text
    # The SDK must not repeat a create it could not confirm.
    assert rig.client.options == [{"max_retries": 0, "timeout": 180.0}]


def test_the_run_key_is_announced_the_moment_the_session_exists(rig: Rig) -> None:
    rig.launch()
    assert rig.hooked == [("sesn_001", "sesn_001")]


def test_launch_writes_a_run_trace_record(rig: Rig) -> None:
    rig.launch()
    [(kind, fields)] = rig.traces["sesn_001"].records
    assert kind == "run"
    assert fields["order_id"] == ORDER["order_id"] and fields["branch"] == BRANCH
    assert fields["model"] == "claude-haiku-5-5" and ORDER["instructions"] in fields["prompt"]
    assert rig.traces["sesn_001"].header == {"graph": "main", "issue": "42"}


def test_the_token_goes_only_to_the_repository_resource(rig: Rig) -> None:
    rig.launch()
    text = repr(rig.session.create_kwargs["initial_events"]) + repr(rig.session.create_kwargs["metadata"])
    assert TOKEN not in text
    assert all(TOKEN not in str(fields) for _kind, fields in rig.traces["sesn_001"].records)


def test_budget_is_a_hard_dollar_cap_in_cents() -> None:
    rig = Rig(budget="2.5")
    rig.launch()
    assert rig.session.create_kwargs["budget"] == {
        "type": "limit",
        "max_list_cost": {"amount": "250", "currency": "USD"},
    }


@pytest.mark.parametrize("bad", ["abc", "0", "-3"])
def test_a_garbage_budget_is_a_startup_error_not_no_cap(bad: str) -> None:
    rig = Rig(budget=bad)
    with pytest.raises(AgentStartupError, match="BUDGET_USD"):
        rig.launch()
    assert rig.client.count("sessions.create") == 0


def test_a_blank_model_runs_the_default_and_a_cursor_model_is_refused(rig: Rig) -> None:
    rig.launch(who="", model="")
    assert rig.session.create_kwargs["agent"]["model"] == "claude-sonnet-5-5"

    other = Rig()
    with pytest.raises(AgentStartupError, match="provider"):
        other.launch(who="grok-4.7", model="grok-4.7")
    assert other.client.count("sessions.create") == 0


def test_launch_refuses_until_setup_has_stored_the_ids(rig: Rig) -> None:
    rig.config = {}
    with pytest.raises(AgentStartupError, match="setup") as caught:
        rig.launch()
    assert "agent_id" in str(caught.value) and not caught.value.retryable
    assert rig.client.calls == []


def test_launch_needs_a_github_token_and_a_github_repo() -> None:
    rig = Rig(token="")
    with pytest.raises(AgentStartupError, match="GH_TOKEN"):
        rig.launch()
    with pytest.raises(AgentStartupError, match="not a GitHub repository"):
        Rig().launch(repo_url="https://gitlab.com/acme/widgets")


def test_pictures_become_image_blocks() -> None:
    rig = Rig()
    rig.runtime._resolve_pictures = lambda urls, **_kw: (
        [ns(url="https://img.example/a.png", data=b"", mime_type=""), ns(url="", data=b"\x89PNG", mime_type="image/png")],
        ["dropped"],
    )
    rig.launch(pictures=["x", "y", "z"])
    blocks = rig.session.create_kwargs["initial_events"][0]["content"]
    assert [b["type"] for b in blocks] == ["text", "image", "image"]
    assert blocks[1]["source"] == {"type": "url", "url": "https://img.example/a.png"}
    assert blocks[2]["source"]["type"] == "base64" and blocks[2]["source"]["media_type"] == "image/png"


def test_a_fix_order_checks_out_the_branch_and_forbids_a_new_pull_request() -> None:
    rig = Rig()
    rig.launch(ref="samdesk/issue-7-aaaa1111", fixes_pr="9", issue="9")
    kw = rig.session.create_kwargs
    assert kw["resources"][0]["checkout"] == {"type": "branch", "name": "samdesk/issue-7-aaaa1111"}
    assert kw["metadata"]["kind"] == "fix" and kw["metadata"]["branch"] == "samdesk/issue-7-aaaa1111"
    assert kw["metadata"]["fixes_pr"] == "9"
    text = kw["initial_events"][0]["content"][0]["text"]
    assert "git push origin samdesk/issue-7-aaaa1111" in text
    assert "do not open a pull request" in text.lower()
    assert "create_pull_request" not in text


def test_a_fix_that_names_only_the_pull_reads_its_branch_from_github() -> None:
    rig = Rig()
    rig.github.add_pull("acme", "widgets", "feature/x", 9)
    rig.launch(fixes_pr="9", issue="9")
    assert rig.session.create_kwargs["resources"][0]["checkout"]["name"] == "feature/x"


# --- polling: finished means idle + end_turn + a PR ---------------------------


def test_a_running_session_is_running(rig: Rig) -> None:
    rig.launch()
    assert rig.runtime.poll("sesn_001").status == "running"
    assert rig.client.count("sessions.events.list") == 0, "a running poll reads the session only"


def test_idle_with_end_turn_and_a_pull_request_is_a_handoff(rig: Rig) -> None:
    rig.launch()
    url = rig.github.add_pull("acme", "widgets", BRANCH, 5)
    rig.client.go_idle("sesn_001", "end_turn")

    state = rig.runtime.poll("sesn_001")

    assert state.status == "running"  # the manager, not the runtime, writes finished
    assert state.result == url and state.provider_finished
    assert rig.github.calls[-1][1] == "/repos/acme/widgets/pulls"
    assert rig.github.calls[-1][2]["head"] == f"acme:{BRANCH}"


def test_a_pull_request_while_the_agent_still_works_is_not_done(rig: Rig) -> None:
    rig.launch()
    rig.github.add_pull("acme", "widgets", BRANCH, 5)
    assert rig.runtime.poll("sesn_001").result == ""
    assert not [c for c in rig.github.calls if c[0] == "GET"], "GitHub is asked only once idle"


def test_idle_with_end_turn_and_no_pull_request_is_an_error(rig: Rig) -> None:
    rig.launch()
    rig.client.go_idle("sesn_001", "end_turn")
    state = rig.runtime.poll("sesn_001")
    assert state.status == "error"
    assert "no pull request" in state.detail and BRANCH in state.detail


def test_a_failed_github_lookup_is_not_read_as_no_pull_request(rig: Rig) -> None:
    rig.launch()
    rig.client.go_idle("sesn_001", "end_turn")
    rig.github.error = "HTTP 502"
    with pytest.raises(AgentRunError, match="502"):
        rig.runtime.poll("sesn_001")


def test_a_closed_pull_request_still_counts_and_an_open_one_wins(rig: Rig) -> None:
    rig.launch()
    rig.github.add_pull("acme", "widgets", BRANCH, 5, state="closed")
    open_url = rig.github.add_pull("acme", "widgets", BRANCH, 6, state="open")
    rig.client.go_idle("sesn_001", "end_turn")
    assert rig.runtime.poll("sesn_001").result == open_url


def test_a_finished_fix_reports_the_existing_pull() -> None:
    rig = Rig()
    rig.launch(ref="samdesk/issue-7-aaaa1111", fixes_pr="9", issue="9")
    rig.github.shas["samdesk/issue-7-aaaa1111"] = "sha1"  # the agent pushed
    rig.client.go_idle("sesn_001", "end_turn")
    state = rig.runtime.poll("sesn_001")
    assert state.result == "https://github.com/acme/widgets/pull/9" and state.provider_finished


def test_budget_reached_is_an_error_and_sends_nothing(rig: Rig) -> None:
    rig.launch()
    rig.client.go_idle("sesn_001", "budget_reached")
    state = rig.runtime.poll("sesn_001")
    assert (state.status, state.detail) == ("error", "budget reached")
    assert rig.client.count("sessions.events.send") == 0


def test_requires_action_is_an_error_and_the_session_is_interrupted(rig: Rig) -> None:
    rig.launch()
    rig.client.go_idle("sesn_001", "requires_action")
    state = rig.runtime.poll("sesn_001")
    assert state.status == "error" and "requires_action" in state.detail
    assert rig.client.interrupts == ["sesn_001"]


def test_retries_exhausted_and_refusal_are_errors(rig: Rig) -> None:
    rig.launch()
    rig.client.go_idle("sesn_001", "retries_exhausted")
    assert "retries_exhausted" in rig.runtime.poll("sesn_001").detail
    rig.client.go_idle("sesn_001", "refusal")
    assert "refused" in rig.runtime.poll("sesn_001").detail


def test_a_terminated_session_is_an_error_with_its_reason(rig: Rig) -> None:
    rig.launch()
    rig.client.terminate("sesn_001", "Your credit balance is too low to access the API")
    state = rig.runtime.poll("sesn_001")
    assert state.status == "error" and "credit balance is too low" in state.detail
    assert rig.account_errors and rig.account_errors[0][0] == "credit"


def test_a_vanished_session_is_an_error_and_an_api_blip_is_retried(rig: Rig) -> None:
    assert rig.runtime.poll("sesn_404").status == "error"
    rig.launch()
    rig.client.failures["sessions.retrieve"] = [api_error(500, "boom")]
    with pytest.raises(AgentRunError):
        rig.runtime.poll("sesn_001")
    assert rig.runtime.poll("sesn_001").status == "running"


# --- cancel -------------------------------------------------------------------


def test_cancel_interrupts_a_running_session_and_confirms_idle(rig: Rig) -> None:
    rig.launch()
    assert rig.runtime.cancel("sesn_001") == ["sesn_001"]
    assert rig.client.interrupts == ["sesn_001"]
    assert rig.session.status == "idle"
    assert rig.client.names("agents.") == [] and not any(
        name.endswith(("archive", "delete")) for name in rig.client.names()
    )


def test_cancel_sends_nothing_to_a_session_that_is_already_idle_or_over(rig: Rig) -> None:
    rig.launch()
    rig.client.go_idle("sesn_001")
    assert rig.runtime.cancel("sesn_001") == []
    rig.client.terminate("sesn_001")
    assert rig.runtime.cancel("sesn_001") == []
    assert rig.runtime.cancel("sesn_gone") == []
    assert rig.client.count("sessions.events.send") == 0


def test_cancel_that_does_not_land_raises_so_the_manager_keeps_the_order(rig: Rig) -> None:
    rig.launch()
    rig.client.interrupt_works = False
    with pytest.raises(AgentRunError, match="still running"):
        rig.runtime.cancel("sesn_001")
    assert rig.client.interrupts == ["sesn_001"]


# --- restart ------------------------------------------------------------------


def test_a_new_process_polls_a_session_from_its_id_alone(rig: Rig) -> None:
    rig.launch()
    url = rig.github.add_pull("acme", "widgets", BRANCH, 5)
    rig.client.go_idle("sesn_001")

    from ClaudeCloudManager.runtime import ClaudeCloudFactory

    reborn = ClaudeCloudFactory(
        client=rig.client, config=lambda: {}, github=rig.github, follow_traces=False
    )
    assert reborn.poll("sesn_001").result == url
    assert rig.client.count("sessions.create") == 1


# --- errors: startup vs run ---------------------------------------------------


def _create_fails(rig: Rig, exc: Exception) -> None:
    rig.client.failures["sessions.create"] = exc


def test_auth_failure_is_a_non_retryable_startup_error_and_is_recorded(rig: Rig) -> None:
    _create_fails(rig, api_error(401, "invalid x-api-key"))
    with pytest.raises(AgentStartupError, match="ANTHROPIC_API_KEY") as caught:
        rig.launch()
    assert not caught.value.retryable
    assert rig.account_errors[0][0] == "auth"
    assert rig.client.count("sessions.create") == 1


def test_credit_exhaustion_is_a_non_retryable_startup_error_and_is_recorded(rig: Rig) -> None:
    _create_fails(rig, api_error(400, "Your credit balance is too low to access the Anthropic API."))
    with pytest.raises(AgentStartupError, match="credit balance is too low") as caught:
        rig.launch()
    assert not caught.value.retryable
    assert rig.account_errors[0][0] == "credit"


def test_a_4xx_on_create_and_an_unreachable_repo_are_startup_errors(rig: Rig) -> None:
    _create_fails(rig, api_error(400, "resources[0].url: repository is not accessible"))
    with pytest.raises(AgentStartupError, match="not accessible") as caught:
        rig.launch()
    assert not caught.value.retryable


def test_the_token_never_appears_in_an_error(rig: Rig) -> None:
    _create_fails(rig, api_error(400, f"bad authorization_token {TOKEN}"))
    with pytest.raises(AgentStartupError) as caught:
        rig.launch()
    assert TOKEN not in str(caught.value)


def test_rate_limit_is_retryable_with_the_servers_delay(rig: Rig) -> None:
    _create_fails(rig, api_error(429, "rate limited", headers={"retry-after": "7"}))
    with pytest.raises(AgentStartupError) as caught:
        rig.launch()
    assert caught.value.retryable and caught.value.retry_after == 7.0


def test_a_create_that_timed_out_but_made_the_session_is_adopted_not_repeated(rig: Rig) -> None:
    rig.client.create_creates_before_failing = True
    handle = rig.launch()
    assert handle.run_key == "sesn_001"
    assert rig.client.count("sessions.create") == 1
    assert len(rig.client.sessions) == 1
    assert rig.hooked == [("sesn_001", "sesn_001")]


@pytest.mark.parametrize("failure", [timeout_error(), api_error(500, "internal error")])
def test_an_unconfirmed_create_that_left_no_session_is_never_repeated(rig: Rig, failure) -> None:
    from ClaudeCloudManager.runtime import LaunchOutcomeUnknown
    from samdesk_contracts import AgentError

    _create_fails(rig, failure)
    with pytest.raises(LaunchOutcomeUnknown) as caught:
        rig.launch()
    # Not an AgentError: the manager keeps its launch mark and never relaunches.
    assert not isinstance(caught.value, AgentError)
    assert rig.client.count("sessions.create") == 1


def test_an_unconfirmed_create_whose_lookup_fails_is_also_never_repeated(rig: Rig) -> None:
    from ClaudeCloudManager.runtime import LaunchOutcomeUnknown

    _create_fails(rig, timeout_error())
    rig.client.failures["sessions.list"] = api_error(500, "list down")
    with pytest.raises(LaunchOutcomeUnknown):
        rig.launch()
    assert rig.client.count("sessions.create") == 1


# --- traces and the reconnect pattern -----------------------------------------


def _wait(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached")


def test_events_map_to_trace_records_and_duplicates_are_dropped() -> None:
    from ClaudeCloudManager.events import SessionFollower

    rig = Rig()
    rig.launch()
    sid = "sesn_001"
    trace = rig.traces[sid]
    follower = SessionFollower(lambda: rig.client, sid, trace=trace, run_open=lambda _s: True)
    emit = rig.client.emit
    emit(sid, "agent.thinking")
    emit(sid, "agent.message", content=[ns(type="text", text="Looking "), ns(type="text", text="around")])
    emit(sid, "agent.tool_use", name="bash", input={"command": "ls"}, evaluated_permission="allow")
    emit(sid, "agent.tool_result", tool_use_id="x", content=[ns(type="text", text="README.md")], is_error=False)
    emit(sid, "agent.mcp_tool_use", name="create_pull_request", mcp_server_name="github", input={"head": BRANCH}, evaluated_permission="allow")
    emit(sid, "agent.mcp_tool_result", mcp_tool_use_id="y", content=[ns(type="text", text="ok")], is_error=False)
    emit(
        sid,
        "span.model_request_end",
        model_usage={"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 1, "cache_creation_input_tokens": 2},
    )
    emit(sid, "session.usage", usage={"input_tokens": 10, "output_tokens": 5, "list_cost": {"amount": "123", "currency": "USD"}}, budget=None)
    emit(sid, "session.error", error={"type": "unknown_error", "message": "blip"})
    for event in list(rig.session.events) + list(rig.session.events):
        follower.handle(event)

    records = dict()
    for kind, fields in trace.records[1:]:
        records.setdefault(kind, []).append(fields)
    assert records["assistant"] == [{"text": "Looking around", "event_id": records["assistant"][0]["event_id"]}]
    assert records["thinking"][0]["text"] == "", "a thinking event carries no text"
    names = [f.get("name") for f in records["tool_call"] if "name" in f]
    assert names == ["bash", "create_pull_request"]
    assert [f["mcp_server"] for f in records["tool_call"] if f.get("mcp_server")] == ["github"]
    assert [f["result"] for f in records["tool_call"] if "result" in f] == ["README.md", "ok"]
    assert records["usage"][0]["model_usage"]["input_tokens"] == 10
    assert records["cost"][0]["list_cost"] == {"amount": "123", "currency": "USD"}
    assert "error" in records
    assert any("cost list_cost=USD 1.23" in line for line in trace.lines)
    assert len(trace.records) == 1 + 9, "the second pass over the same events added nothing"


def test_the_follower_overlaps_stream_and_history_and_dedupes_by_id() -> None:
    rig = Rig(follow=True)
    rig.runtime.linger_sec = 30
    rig.launch()
    sid = "sesn_001"
    trace = rig.traces[sid]
    rig.client.emit(sid, "agent.message", content=[ns(type="text", text="before")])
    _wait(lambda: any(k == "assistant" for k in trace.kinds()))
    # A new event arrives on the live stream; the history list also holds it.
    rig.client.emit(sid, "agent.message", content=[ns(type="text", text="after")])
    _wait(lambda: sum(k == "assistant" for k in trace.kinds()) == 2)
    # The stream is opened before the history is read (the documented order).
    order = [name for name in rig.client.names() if name.startswith("sessions.events.")]
    assert order[:2] == ["sessions.events.stream", "sessions.events.list"]
    rig.runtime.close()
    assert all(s.closed for s in rig.client.streams[sid])
    assert sum(k == "assistant" for k in trace.kinds()) == 2


def test_the_follower_reconnects_after_a_dropped_stream_without_repeating_events() -> None:
    rig = Rig(follow=True)
    rig.runtime.linger_sec = 30
    rig.launch()
    sid = "sesn_001"
    trace = rig.traces[sid]
    rig.client.emit(sid, "agent.message", content=[ns(type="text", text="one")])
    _wait(lambda: sum(k == "assistant" for k in trace.kinds()) == 1)
    rig.client.streams[sid][0].push(ConnectionError("reset"))
    _wait(lambda: len(rig.client.streams[sid]) == 2)
    rig.client.emit(sid, "agent.message", content=[ns(type="text", text="two")])
    _wait(lambda: sum(k == "assistant" for k in trace.kinds()) == 2)
    assert [f["text"] for k, f in trace.records if k == "assistant"] == ["one", "two"]
    assert "stream_error" in trace.kinds()
    rig.runtime.close()


def test_a_quiet_finished_session_stops_being_followed() -> None:
    rig = Rig(follow=True)
    rig.launch()
    rig.client.go_idle("sesn_001")
    follower = rig.runtime._followers["sesn_001"]
    _wait(lambda: not follower.alive, timeout=3.0)
    assert all(s.closed for s in rig.client.streams["sesn_001"])
    rig.runtime.close()


def test_follow_reattaches_a_session_that_outlived_the_process() -> None:
    rig = Rig()
    rig.launch()
    rig.client.emit("sesn_001", "agent.message", content=[ns(type="text", text="earlier work")])

    from ClaudeCloudManager.runtime import ClaudeCloudFactory

    traces: dict[str, FakeTrace] = {}
    reborn = ClaudeCloudFactory(
        client=rig.client,
        config=lambda: {},
        trace_factory=lambda sid, **h: traces.setdefault(sid, FakeTrace(sid, **h)),
    )
    reborn.linger_sec = 30
    reborn.stream_retry_sec = 0.05
    reborn.follow("sesn_001", "sesn_001")
    reborn.follow("sesn_001", "sesn_001")  # one follower per session
    trace = traces["sesn_001"]
    _wait(lambda: "assistant" in trace.kinds())
    assert trace.kinds()[0] == "reattach"
    assert len([s for s in rig.client.streams["sesn_001"] if not s.closed]) == 1
    reborn.close()


# --- review fixes (#567) ---------------------------------------------------------


def test_a_fix_that_pushed_nothing_is_an_error_and_a_second_pull_is_reported() -> None:
    rig = Rig()
    rig.launch(ref="fix/x", fixes_pr="9")
    assert rig.session.metadata["base_sha"] == "sha0"
    rig.client.go_idle("sesn_001", "end_turn")
    state = rig.runtime.poll("sesn_001")
    assert state.status == "error" and "nothing was pushed" in state.detail

    rig.github.shas["fix/x"] = "sha1"
    rig.github.add_pull("acme", "widgets", "fix/x", 9)
    rig.github.add_pull("acme", "widgets", "fix/x", 10)
    state = rig.runtime.poll("sesn_001")
    assert state.status == "error" and "#10" in state.detail


def test_a_new_order_with_a_trunk_ref_branches_from_it_and_opens_a_pull_into_it() -> None:
    rig = Rig()
    order = dict(ORDER, ref="develop")
    rig.runtime.launch(order)
    kw = rig.session.create_kwargs
    assert rig.session.metadata["kind"] == "order" and rig.session.metadata["branch"] == BRANCH
    assert kw["resources"][0]["checkout"] == {"type": "branch", "name": "develop"}
    text = kw["initial_events"][0]["content"][0]["text"]
    assert f"Create the branch `{BRANCH}` from `develop`" in text
    assert "into `develop`" in text and "git push origin develop" not in text
    assert "fixes_pr" not in order


def test_a_ref_with_an_open_pull_is_a_fix_and_the_order_carries_the_pull_number() -> None:
    rig = Rig()
    rig.github.add_pull("acme", "widgets", "feature/x", 9)
    order = dict(ORDER, ref="feature/x")
    rig.runtime.launch(order)
    assert rig.session.metadata["kind"] == "fix" and rig.session.metadata["fixes_pr"] == "9"
    assert order["fixes_pr"] == "9", "the loop stores this on the run"


def test_a_fix_is_refused_when_its_branch_is_the_default_branch() -> None:
    rig = Rig()
    rig.github.add_pull("acme", "widgets", "main", 3)
    with pytest.raises(AgentStartupError, match="default branch"):
        rig.launch(ref="main")
    assert rig.client.count("sessions.create") == 0


def test_a_github_failure_while_classifying_the_order_is_a_retryable_startup_error() -> None:
    rig = Rig()
    rig.github.error = "HTTP 502"
    with pytest.raises(AgentStartupError) as caught:
        rig.launch(ref="develop")
    assert caught.value.retryable and rig.client.count("sessions.create") == 0


def test_the_model_is_the_orders_then_the_stored_setup_model_then_the_default() -> None:
    rig = Rig()
    rig.config["model"] = "claude-opus-5-5"
    rig.launch(who="", model="")
    assert rig.session.create_kwargs["agent"]["model"] == "claude-opus-5-5"
    other = Rig()
    other.config["model"] = "claude-opus-5-5"
    other.launch(who="anthropic:claude-haiku-5-5")
    assert other.session.create_kwargs["agent"]["model"] == "claude-haiku-5-5"
    bare = Rig()
    bare.config["model"] = ""
    bare.launch(who="auto", model="auto")
    assert bare.session.create_kwargs["agent"]["model"] == "claude-sonnet-5-5"


def _vault_with_credential(rig: Rig) -> None:
    rig.client.beta.vaults.credentials.create(
        "vlt_001",
        auth={"type": "static_bearer", "mcp_server_url": "https://api.githubcopilot.com/mcp/", "token": "old"},
    )


def test_a_rotated_token_refreshes_the_vault_credential_before_the_session_starts() -> None:
    rig = Rig()
    _vault_with_credential(rig)
    rig.config["token_hash"] = wire.token_digest("ghp_" + "z" * 36)  # stored for a previous token

    rig.launch()

    names = rig.client.names()
    assert names.index("vaults.credentials.update") < names.index("sessions.create")
    assert rig.client.credentials["vlt_001"][0].token == TOKEN
    assert rig.synced == [wire.token_digest(TOKEN)]
    # Same token again: nothing to refresh.
    rig.config["token_hash"] = rig.synced[0]
    rig.launch(order_id="b" * 32)
    assert rig.client.count("vaults.credentials.update") == 1


def test_a_failed_credential_refresh_stops_the_launch_before_any_session() -> None:
    rig = Rig()
    _vault_with_credential(rig)
    rig.config["token_hash"] = ""
    rig.client.failures["vaults.credentials.update"] = api_error(500, f"boom {TOKEN}")
    with pytest.raises(AgentStartupError, match="could not") as caught:
        rig.launch()
    assert TOKEN not in str(caught.value)
    assert rig.client.count("sessions.create") == 0 and rig.synced == []


def test_calls_are_bounded_so_a_slow_one_cannot_stall_the_loop() -> None:
    from ClaudeCloudManager.runtime import CALL_TIMEOUT_SEC, CREATE_TIMEOUT_SEC, ClaudeCloudFactory

    runtime = ClaudeCloudFactory(api_key="sk-ant-x")
    client = runtime.client()
    assert client.max_retries == 1 and CALL_TIMEOUT_SEC <= 20 and CREATE_TIMEOUT_SEC > CALL_TIMEOUT_SEC
    assert getattr(client.timeout, "read", client.timeout) == CALL_TIMEOUT_SEC


def test_the_follower_resumes_after_its_saved_cursor_and_saves_its_progress() -> None:
    rig = Rig(follow=False)
    rig.launch()
    sid = "sesn_001"
    first = rig.client.emit(sid, "agent.message", content=[ns(type="text", text="old")])
    rig.client.emit(sid, "agent.message", content=[ns(type="text", text="new")])
    saved: dict[str, str] = {sid: first.id}
    rig.runtime._cursor_store = (lambda s: saved.get(s, ""), lambda s, e: saved.__setitem__(s, e))
    rig.runtime.follow_traces = True
    rig.runtime.linger_sec = 30
    rig.runtime.stream_retry_sec = 0.05
    rig.runtime.follow(sid)
    trace = rig.traces[sid]
    _wait(lambda: any(k == "assistant" for k in trace.kinds()))
    assert [f["text"] for k, f in trace.records if k == "assistant"] == ["new"]
    assert saved[sid] == rig.session.events[-1].id
    rig.runtime.close()
