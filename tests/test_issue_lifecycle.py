"""Where a ticket stands lives in Redis. GitHub is told nothing but ``Closes #N``.

``FakeGh`` stands in for GitHub and ``FakeCloudFactory`` for the VM. Two things
are pinned here: the factory never writes a label or a comment on an issue,
and Issue Selector's view of which tickets are taken follows from the
registry the factory keeps (``WORK``, ``CLOUDRUN``, ``CLOUDFINISHED``).
"""

from __future__ import annotations

import pytest
from conftest import TEST_INPUT_ID
from samdesk_canvas.testing import FakeGh
from samdesk_contracts.wire import cloud as wire
from samdesk_contracts.wire import remote as remote_wire
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.claims import CLAIMED, FAILED, issue_claims
from test_board_models import _merge_board, host, server  # noqa: F401 - fixtures

pytestmark = pytest.mark.redis

REPO_URL = "https://github.com/acme/widgets"
INSTRUCTIONS = "Explain the reset."
TITLE = "Document the reset"


def place_order(redis_client, *, issue: str, order_id: str = "", repo_url: str = REPO_URL) -> str:
    order_id = order_id or wire.new_order_id()
    try:
        work_wire.dispatch_work(
            redis_client,
            TEST_INPUT_ID,
            {
                "order_id": order_id,
                "repo_url": repo_url,
                "title": TITLE,
                "instructions": INSTRUCTIONS,
                "auto_pr": True,
                "issue": issue,
            },
        )
    except getattr(work_wire, "WorkUndelivered", ()):
        # No factory is subscribed in these tests. dispatch_work reports that,
        # and leaves the WORK hash these tests read in place.
        pass
    return order_id


def claims(redis_client, *, sent: set[str] | None = None, repo: str = "widgets"):
    return issue_claims(redis_client, "acme", repo, sent or set())


def issue_writes(gh: FakeGh) -> list[tuple[str, str]]:
    """Every call that changed an issue: labels, comments, state."""
    return [
        (method, path)
        for method, path, _query, _body in gh.calls
        if method != "GET" and "/pulls/" not in path
    ]


def finish(redis_client, order_id: str, status: str) -> None:
    redis_client.xadd(
        wire.CLOUDFINISHED_STREAM,
        wire.cloudfinished_fields(order_id=order_id, status=status),
    )


# --- the factory leaves the issue alone -------------------------------------


def test_a_startup_failure_writes_nothing_to_the_issue(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    gh = FakeGh()
    gh.add_issue(41, TITLE, INSTRUCTIONS)
    CursorCloudFactory.github = gh
    fake_cloud_factory.startup_error = "no CURSOR_API_KEY in the environment"
    place_order(redis_client, issue="41")

    assert CursorCloudFactory.poll_orders() == 0

    assert issue_writes(gh) == []
    assert gh.issues[0].labels == ("agent-ready",)


def test_a_run_error_writes_nothing_to_the_issue(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    gh = FakeGh()
    gh.add_issue(41, TITLE, INSTRUCTIONS)
    CursorCloudFactory.github = gh
    fake_cloud_factory.run_error = "the agent could not find the file"
    fake_cloud_factory.polls_before_finish = 0
    place_order(redis_client, issue="41")

    assert CursorCloudFactory.poll_orders() == 1
    assert CursorCloudFactory.poll_runs(force=True) == 1

    assert issue_writes(gh) == []


def test_a_pull_request_is_linked_to_its_issue_and_nothing_else_is_written(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    gh = FakeGh()
    gh.add_issue(41, TITLE, INSTRUCTIONS)
    gh.add_pull_request(1, body="Shipped the reset.")
    CursorCloudFactory.github = gh
    place_order(redis_client, issue="41")

    assert CursorCloudFactory.poll_orders() == 1
    assert CursorCloudFactory.poll_runs(force=True) == 0
    assert CursorCloudFactory.poll_runs(force=True) == 1

    assert gh.pull_requests[0].body.count("Closes #41") == 1
    assert "Shipped the reset." in gh.pull_requests[0].body
    assert "Closes #41" not in fake_cloud_factory.launches[0]["instructions"]
    assert issue_writes(gh) == []
    assert gh.issues[0].labels == ("agent-ready",)


def test_a_reject_writes_nothing_to_the_issue(
    CursorCloudFactory, redis_client
) -> None:
    gh = FakeGh()
    gh.add_issue(41, TITLE, INSTRUCTIONS)
    CursorCloudFactory.github = gh
    order_id = place_order(redis_client, issue="41")

    assert CursorCloudFactory.poll_orders() == 1
    assert CursorCloudFactory.reject(order_id) is True

    assert issue_writes(gh) == []


def test_a_pull_request_number_is_not_linked(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    """Merge Resolver stores a pull number in the same field as a ticket."""
    gh = FakeGh()
    gh.add_pull_request(12, title="stuck")
    CursorCloudFactory.github = gh
    place_order(redis_client, issue="12")

    assert CursorCloudFactory.poll_orders() == 1
    assert CursorCloudFactory.poll_runs(force=True) == 0
    assert CursorCloudFactory.poll_runs(force=True) == 1

    assert gh.pull_requests[0].body == ""
    assert issue_writes(gh) == []


def test_a_ticket_with_no_token_is_a_warning_not_a_silent_skip(
    CursorCloudFactory, fake_cloud_factory, redis_client, monkeypatch, caplog
) -> None:
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    CursorCloudFactory.github = None
    place_order(redis_client, issue="41")

    with caplog.at_level("WARNING", logger="CursorCloudFactory.manager"):
        assert CursorCloudFactory.poll_orders() == 1
        assert CursorCloudFactory.poll_runs(force=True) == 0
        assert CursorCloudFactory.poll_runs(force=True) == 1

    assert any("#41 not linked" in record.getMessage() for record in caplog.records)


# --- what Issue Selector reads back ------------------------------------------


def test_an_order_nobody_picked_up_is_not_a_claim_unless_this_process_sent_it(
    redis_client,
) -> None:
    order_id = place_order(redis_client, issue="7")

    assert claims(redis_client) == {}
    assert claims(redis_client, sent={order_id}) == {7: (CLAIMED, "")}


def test_an_order_a_stage_holds_keeps_its_claim_past_the_session_window(
    redis_client, monkeypatch
) -> None:
    from samdesk_contracts.wire import claims as claims_module

    clock = [1000.0]
    monkeypatch.setattr(claims_module.time, "monotonic", lambda: clock[0])
    sent = claims_module.SessionOrders()
    held_id = place_order(redis_client, issue="7")
    lost_id = place_order(redis_client, issue="8")
    sent.remember([held_id, lost_id])
    holder = work_wire.holder_id("g", "stage-1")
    redis_client.hset(work_wire.work_key(held_id), work_wire.HELD_BY_FIELD, holder)
    redis_client.hset(f"RUNNER:MEMBER:{holder}", mapping={"v": "1"})

    assert claims(redis_client, sent=sent.live()) == {7: (CLAIMED, ""), 8: (CLAIMED, "")}
    clock[0] += claims_module.SESSION_CLAIM_TTL_SEC + 1
    # Past the window the order nobody holds is free again; the held one is not.
    assert claims(redis_client, sent=sent.live()) == {7: (CLAIMED, "")}
    # A clean stop moved the member hash to the kept copy: still held.
    redis_client.delete(f"RUNNER:MEMBER:{holder}")
    redis_client.hset(f"RUNNER:KEPT:{holder}", mapping={"v": "1"})
    assert claims(redis_client, sent=sent.live()) == {7: (CLAIMED, "")}
    # The keep expired (or the graph was forgotten): the mark lapses by itself.
    redis_client.delete(f"RUNNER:KEPT:{holder}")
    assert claims(redis_client, sent=sent.live()) == {}
    # The stage sent or replaced it: the mark is gone and so is the claim.
    redis_client.hset(f"RUNNER:MEMBER:{holder}", mapping={"v": "1"})
    assert claims(redis_client, sent=sent.live()) == {7: (CLAIMED, "")}
    redis_client.hdel(work_wire.work_key(held_id), work_wire.HELD_BY_FIELD)
    assert claims(redis_client, sent=sent.live()) == {}


def test_release_holds_clears_one_member_or_a_whole_graph(redis_client) -> None:
    a = place_order(redis_client, issue="1")
    b = place_order(redis_client, issue="2")
    c = place_order(redis_client, issue="3")
    for order, holder in ((a, "g:s1"), (b, "g:s2"), (c, "other:s1")):
        redis_client.hset(work_wire.work_key(order), work_wire.HELD_BY_FIELD, holder)
    assert work_wire.release_holds(redis_client, "g", "s1") == 1
    assert not redis_client.hget(work_wire.work_key(a), work_wire.HELD_BY_FIELD)
    assert work_wire.release_holds(redis_client, "g") == 1
    assert not redis_client.hget(work_wire.work_key(b), work_wire.HELD_BY_FIELD)
    assert redis_client.hget(work_wire.work_key(c), work_wire.HELD_BY_FIELD) == "other:s1"


def test_a_running_run_and_a_handed_off_pull_request_both_hold_the_ticket(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    gh = FakeGh()
    gh.add_issue(41, TITLE, INSTRUCTIONS)
    gh.add_pull_request(1)
    CursorCloudFactory.github = gh
    place_order(redis_client, issue="41")

    assert CursorCloudFactory.poll_orders() == 1
    assert claims(redis_client) == {41: (CLAIMED, "")}

    assert CursorCloudFactory.poll_runs(force=True) == 0
    assert CursorCloudFactory.poll_runs(force=True) == 1
    assert claims(redis_client) == {41: (CLAIMED, "")}


def test_a_startup_failure_and_a_run_error_come_back_marked_failed(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    fake_cloud_factory.startup_error = "no CURSOR_API_KEY in the environment"
    place_order(redis_client, issue="41")
    assert CursorCloudFactory.poll_orders() == 0
    assert claims(redis_client) == {41: (FAILED, "could not start")}

    fake_cloud_factory.startup_error = ""
    fake_cloud_factory.run_error = "the agent could not find the file"
    fake_cloud_factory.polls_before_finish = 0
    place_order(redis_client, issue="42")
    assert CursorCloudFactory.poll_orders() == 1
    assert CursorCloudFactory.poll_runs(force=True) == 1
    assert claims(redis_client)[42] == (FAILED, "run failed")


def test_a_rejected_order_returns_to_the_board_unmarked(
    CursorCloudFactory, redis_client
) -> None:
    order_id = place_order(redis_client, issue="41")
    assert CursorCloudFactory.poll_orders() == 1
    assert claims(redis_client) == {41: (CLAIMED, "")}

    assert CursorCloudFactory.reject(order_id) is True

    assert claims(redis_client) == {}


def test_an_aborted_run_stays_marked_failed(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    """Abort files the ticket as failed. A reject clears it instead."""
    place_order(redis_client, issue="41")
    assert CursorCloudFactory.poll_orders() == 1
    agent_id = fake_cloud_factory.launches[0]["agent_id"]

    assert CursorCloudFactory.cancel(agent_id) is True

    assert claims(redis_client) == {41: (FAILED, "run failed")}


def test_a_cancel_during_retry_offers_the_ticket_again(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    """Backoff is still a claim. Cancel is not a failure and not a claim."""
    fake_cloud_factory.startup_error = "rate limited"
    fake_cloud_factory.retryable = True
    order_id = place_order(redis_client, issue="41")

    assert CursorCloudFactory.poll_orders() == 0
    assert claims(redis_client, sent={order_id}) == {41: (CLAIMED, "")}

    finish(redis_client, order_id, wire.STATUS_CANCELLED)
    assert CursorCloudFactory.poll_orders() == 0

    assert claims(redis_client, sent={order_id}) == {}
    assert CursorCloudFactory.pending_count == 0


def test_a_cancel_while_minting_offers_the_ticket_again(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    order_id = place_order(redis_client, issue="41")
    real_launch = fake_cloud_factory.launch

    def launch(order):
        finish(redis_client, order["order_id"], wire.STATUS_CANCELLED)
        return real_launch(order)

    fake_cloud_factory.launch = launch
    assert CursorCloudFactory.poll_orders() == 0

    assert fake_cloud_factory.cancelled
    assert claims(redis_client, sent={order_id}) == {}
    assert CursorCloudFactory.pending_count == 0


def test_the_newest_outcome_decides_between_a_failure_and_a_cancel(
    redis_client,
) -> None:
    first = place_order(redis_client, issue="9")
    second = place_order(redis_client, issue="9")
    finish(redis_client, first, wire.STATUS_STARTUP_ERROR)
    finish(redis_client, second, wire.STATUS_CANCELLED)
    assert claims(redis_client) == {}

    third = place_order(redis_client, issue="9")
    finish(redis_client, third, wire.STATUS_STARTUP_ERROR)
    assert claims(redis_client) == {9: (FAILED, "could not start")}


def test_a_new_attempt_takes_the_ticket_back_from_a_failure(redis_client) -> None:
    failed = place_order(redis_client, issue="9")
    finish(redis_client, failed, wire.STATUS_STARTUP_ERROR)
    retry = place_order(redis_client, issue="9")

    assert claims(redis_client) == {9: (FAILED, "could not start")}
    assert claims(redis_client, sent={retry}) == {9: (CLAIMED, "")}


def test_a_remote_run_and_a_held_remote_order_hold_the_ticket(redis_client) -> None:
    redis_client.hset(
        remote_wire.cloudrun_key("bc-remote"),
        mapping=remote_wire.cloudrun_fields(
            order_id="ord-remote",
            repo_url=REPO_URL,
            title="remote",
            status=remote_wire.STATUS_RUNNING,
            machine="desk",
            issue="9",
            repo="acme/widgets",
        ),
    )
    held = place_order(redis_client, issue="12")
    redis_client.rpush(remote_wire.cloudqueue_key("remote-sink"), held)

    assert claims(redis_client) == {
        9: (CLAIMED, ""),
        12: (CLAIMED, ""),
    }


def test_another_repos_orders_are_ignored(redis_client) -> None:
    place_order(redis_client, issue="7", repo_url="https://github.com/acme/other")

    assert claims(redis_client, sent={"anything"}) == {}
    assert claims(redis_client, repo="other", sent=set()) == {}


# --- MergeResolver: "fixing" follows the registry ---------------------------


def test_a_handed_off_fix_frees_the_pull_when_handoff_does_not_hold(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    """MergeResolver passes handoff_holds=False: a finished fix is done."""
    gh = FakeGh()
    gh.add_issue(41, TITLE, INSTRUCTIONS)
    gh.add_pull_request(1)
    CursorCloudFactory.github = gh
    place_order(redis_client, issue="41")

    assert CursorCloudFactory.poll_orders() == 1
    running = issue_claims(redis_client, "acme", "widgets", set(), handoff_holds=False)
    assert running == {41: (CLAIMED, "")}

    assert CursorCloudFactory.poll_runs(force=True) == 0
    assert CursorCloudFactory.poll_runs(force=True) == 1
    assert issue_claims(redis_client, "acme", "widgets", set(), handoff_holds=False) == {}
    # IssueSelector's default still holds the ticket after handoff.
    assert claims(redis_client) == {41: (CLAIMED, "")}


@pytest.mark.usefixtures("offline_preview")
def test_a_restarted_merge_resolver_still_sees_the_running_fix(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    """A fresh instance (canvas restart) reads the live run, not an empty set."""
    import merge_resolver_app

    place_order(redis_client, issue="41")
    assert CursorCloudFactory.poll_orders() == 1

    node = merge_resolver_app.MergeResolver()
    try:
        assert node._read_claims("acme", "widgets") == {41: (CLAIMED, "")}
    finally:
        node.shutdown()


@pytest.mark.usefixtures("offline_preview")
def test_a_failed_fix_comes_back_to_merge_resolver_as_failed(
    CursorCloudFactory, fake_cloud_factory, redis_client
) -> None:
    import merge_resolver_app

    fake_cloud_factory.startup_error = "no CURSOR_API_KEY in the environment"
    place_order(redis_client, issue="41")
    assert CursorCloudFactory.poll_orders() == 0

    node = merge_resolver_app.MergeResolver()
    try:
        assert node._read_claims("acme", "widgets") == {41: (FAILED, "could not start")}
    finally:
        node.shutdown()


def test_merge_resolver_rebuilds_fixing_from_claims_and_keeps_newer_presses(host) -> None:
    """The model's ``_sync_rows``: Redis claims are the record, newer presses survive."""
    import time

    from merge_resolver_model import GateRow

    node, _feed = _merge_board(host)
    rows = [GateRow(n, f"pr {n}", "", f"b{n}", "dev") for n in (1, 2, 3)]
    before = time.monotonic()
    node._stale = {1, 2, 3}  # memory from before a restart or a stale poll
    node._pressed = {3: time.monotonic()}  # pressed after this poll started
    claims = {1: (CLAIMED, ""), 2: (FAILED, "run failed")}

    node._sync_rows(rows, [], claims, before)

    assert node._stale == {1, 3}  # 2 failed: armed again; 3: just pressed
    assert node._failed == {2: "run failed"}

    # Redis unreadable (claims None): the board keeps its own marks.
    node._sync_rows(rows, [], None, time.monotonic())
    assert node._stale == {1, 3}
