"""Branch Selector: PR / Green / Red filters, TARGET then WHEN, and the rename."""

from __future__ import annotations

import json

import pytest
from samdesk_ui.cables import pin_tag
from test_board_models import WAIT, _branch_board, host, server, state_of  # noqa: F401 - fixtures

REPO = "https://github.com/acme/widgets"


def _stock(fake_gh) -> None:
    fake_gh.branches = ["main", "green-b", "red-b", "pending-b", "plain"]
    fake_gh.add_pull_request(11, head="green-b", mergeable=True, title="clean")
    fake_gh.add_pull_request(12, head="red-b", mergeable=False, title="stuck")
    fake_gh.add_pull_request(13, head="pending-b", mergeable=None, title="scoring")
    # A pull whose head the branch list has not returned yet.
    fake_gh.add_pull_request(14, head="extra-b", mergeable=True, title="unlisted")


def _board(fake_gh, host):
    """A BranchSelector model on the headless host, polled once."""
    model, feed, sink = _branch_board(host)
    feed.put("repo", REPO)
    host.start()
    _poll(host)
    return model, sink


def _poll(host) -> None:
    """POLL_REMOTE, then run the loop until that fetch has landed."""
    model = host.model("board")
    host.call("board", "POLL_REMOTE")
    assert host.scheduler.run_until(
        lambda: not model._inflight and not model._again, timeout=WAIT
    ), "the poll to land"


def _names(host) -> list[str]:
    return [row["id"] for row in host.call("board", "LIST_TICKETS")]


def _box(host, name: str, value: bool) -> bool:
    return host.call("board", f"SET_{name}_BOX", {"value": value})


def test_every_checkbox_combination_filters_the_board(fake_gh, host) -> None:
    _stock(fake_gh)
    _board(fake_gh, host)

    assert _names(host) == ["main", "green-b", "red-b", "pending-b", "plain", "extra-b"]
    # Green and Red do nothing while PR is off.
    assert _box(host, "GREEN", True) is False
    assert _box(host, "RED", True) is False
    assert host.snapshot("board")["parameters"]["GREEN"] == "0"
    assert _names(host) == ["main", "green-b", "red-b", "pending-b", "plain", "extra-b"]

    assert _box(host, "PR", True) is True
    assert _names(host) == ["green-b", "red-b", "pending-b", "extra-b"]
    assert _box(host, "GREEN", True) is True
    assert _names(host) == ["green-b", "extra-b"]
    _box(host, "GREEN", False)
    _box(host, "RED", True)
    assert _names(host) == ["red-b"]
    _box(host, "GREEN", True)
    assert _names(host) == ["green-b", "red-b", "extra-b"]
    _box(host, "GREEN", False)
    _box(host, "RED", False)
    assert _names(host) == ["green-b", "red-b", "pending-b", "extra-b"]

    listed = {row["id"]: row for row in host.call("board", "LIST_TICKETS")}
    assert listed["green-b"] == {"id": "green-b", "branch": "green-b", "pr": 11, "mergeable": True}
    assert listed["pending-b"]["pr"] == 13 and listed["pending-b"]["mergeable"] is None
    assert listed["red-b"]["pr"] == 12 and listed["red-b"]["mergeable"] is False


def test_a_click_broadcasts_target_then_when(fake_gh, host) -> None:
    _stock(fake_gh)
    _model, sink = _board(fake_gh, host)
    _box(host, "PR", True)
    assert host.call("board", "SEND_TICKETS", {"ticket_id": "nope"}) is False
    assert host.call("board", "SEND_TICKETS", {"ticket_id": "green-b"}) is True
    assert host.call("board", "SEND_TICKETS", {"ticket_id": "main"}) is False  # hidden while PR is on
    assert sink.events == [("value", "target", "green-b"), ("when", "when")]


def test_highlighting_a_branch_puts_it_on_target_without_firing_when(fake_gh, host) -> None:
    _stock(fake_gh)
    model, sink = _board(fake_gh, host)
    assert sink.events == []
    assert host.call("board", "HIGHLIGHT_TICKET", {"ticket_id": "nope"}) is False
    assert host.call("board", "HIGHLIGHT_TICKET", {"ticket_id": "plain"}) is True
    assert sink.events == [("value", "target", "plain")]  # TARGET, and no WHEN: nothing is sent
    assert host.call("board", "HIGHLIGHT_TICKET", {"ticket_id": "green-b"}) is True
    assert sink.events[-1] == ("value", "target", "green-b")
    assert all(event[0] == "value" for event in sink.events)
    rows = {row["branch"]: row for row in host.snapshot("board")["state"]["rows"]}
    assert rows["green-b"]["highlighted"] is True and rows["plain"]["highlighted"] is False
    assert rows["green-b"]["label"].startswith("> ")
    # A press still sends TARGET, then WHEN, and highlights what it sent.
    sink.events.clear()
    assert host.call("board", "SEND_TICKETS", {"ticket_id": "plain"}) is True
    assert sink.events == [("value", "target", "plain"), ("when", "when")]
    assert model.state()["highlight"] == "plain"


def test_a_saved_highlight_is_on_target_again_at_start(fake_gh, host) -> None:
    _stock(fake_gh)
    model, feed, sink = _branch_board(host)
    feed.put("repo", REPO)
    model.restore({"repo": REPO, "branches": ["main", "plain"], "pulls": {}, "highlight": "plain"})
    host.start()
    assert sink.events == [("value", "target", "plain")]


def test_a_second_poll_sends_the_etag_and_a_304_keeps_the_list(fake_gh, host) -> None:
    fake_gh.etag = 'W/"board"'
    fake_gh.branches = ["main", "topic"]
    fake_gh.add_pull_request(4, head="topic", mergeable=True)
    model, _sink = _board(fake_gh, host)
    assert model._branches == ["main", "topic"]
    assert "topic" in model._pulls
    pulls_before = [path for _method, path, _query, _body in fake_gh.calls if "/pulls/" in path]

    fake_gh.branches = ["main", "topic", "extra"]
    _poll(host)
    assert model._branches == ["main", "topic"]
    assert any(path.endswith("/branches") and match == 'W/"board"' for path, match in fake_gh.matches)
    assert any(path.endswith("/pulls") and match == 'W/"board"' for path, match in fake_gh.matches)
    pulls_after = [path for _method, path, _query, _body in fake_gh.calls if "/pulls/" in path]
    assert pulls_after == pulls_before


def test_a_rate_limit_keeps_the_board(fake_gh, host) -> None:
    fake_gh.branches = ["main", "topic"]
    model, _sink = _board(fake_gh, host)
    assert model._branches == ["main", "topic"]

    fake_gh.rate_limited = True
    fake_gh.branches = ["only"]
    _poll(host)
    assert model._branches == ["main", "topic"]
    assert state_of(host, "board")["status"] == "Rate limit exceeded"


@pytest.mark.canvas
def test_green_and_red_are_disabled_until_pr_is_on_and_a_click_fires(
    fake_gh, harness, monkeypatch
) -> None:
    """The view on a runner: boxes follow PR, a row press is TARGET then WHEN, depth persists."""
    import dearpygui.dearpygui as dpg
    from branch_selector_app import read_parameters

    from samdesk_contracts.chrome import STATUS_FAIL, STATUS_OK

    def branches(field: str = "branch") -> list:
        return [row[field] for row in harness.act(board, "LIST_TICKETS")]

    _stock(fake_gh)
    git = harness.drop("GhAccessNode")
    board = harness.drop("BranchSelector")
    assert tuple(board.user_data("conn_light") or ())[:3] == STATUS_FAIL[:3]
    git.type_into("git_url", REPO)
    harness.board.on_link(
        "graph_editor",
        (
            pin_tag(git.tag_prefix, "repo", "out"),
            pin_tag(board.tag_prefix, "repo", "in"),
        ),
    )
    harness.settle()

    assert board.enabled("pr_box") is True
    assert board.enabled("green_box") is False
    assert board.enabled("red_box") is False
    assert harness.act(board, "SET_GREEN_BOX", value=True) is False
    assert harness.act(board, "SET_RED_BOX", value=True) is False
    assert read_parameters(board.tag_prefix)["GREEN"] == "0"
    # A click on the disabled box does not stick.
    board.click("green_box")
    harness.settle()
    assert read_parameters(board.tag_prefix)["GREEN"] == "0"

    harness.act(board, "POLL_REMOTE")
    harness.wait_until(
        lambda: branches() == ["main", "green-b", "red-b", "pending-b", "plain", "extra-b"],
        message="every branch to list",
    )
    harness.wait_until(
        lambda: tuple(board.user_data("conn_light") or ())[:3] == STATUS_OK[:3],
        message="connection lamp to go green",
    )

    # The PR box is a click on the view; Green and Red follow it.
    board.click("pr_box")
    harness.settle()
    assert board.enabled("green_box") is True
    assert board.enabled("red_box") is True
    assert read_parameters(board.tag_prefix)["PR"] == "1"
    assert branches() == ["green-b", "red-b", "pending-b", "extra-b"]

    assert harness.act(board, "SET_GREEN_BOX", value=True) is True
    assert branches("id") == ["green-b", "extra-b"]
    assert harness.act(board, "SET_GREEN_BOX", value=False) is True
    assert harness.act(board, "SET_RED_BOX", value=True) is True
    assert branches() == ["red-b"]
    assert harness.act(board, "SET_GREEN_BOX", value=True) is True
    assert branches() == ["green-b", "red-b", "extra-b"]
    assert harness.act(board, "SET_GREEN_BOX", value=False) is True
    assert harness.act(board, "SET_RED_BOX", value=False) is True
    assert branches("mergeable") == [True, False, None, True]

    # A row press on the view: the runner writes TARGET, then fires WHEN.
    order: list[tuple] = []
    bus = harness.runner.host.bus
    write = bus.write
    emit = bus.emit

    def wrapped_write(member_id, pin, value):
        if member_id == board.member_id and pin == "target":
            order.append(("target", value))
        return write(member_id, pin, value)

    def wrapped_emit(member_id, pin):
        if member_id == board.member_id and pin == "when":
            order.append(("when",))
        return emit(member_id, pin)

    monkeypatch.setattr(bus, "write", wrapped_write)
    monkeypatch.setattr(bus, "emit", wrapped_emit)

    def green_button() -> str:
        return next(
            (
                suffix
                for suffix in board.suffixes()
                if suffix.startswith("branch_btn_") and board.user_data(suffix) == "green-b"
            ),
            "",
        )

    harness.wait_until(lambda: bool(green_button()), message="the green-b row to be drawn")
    button = green_button()
    board.click(button)
    harness.settle()
    assert order[:2] == [("target", "green-b"), ("when",)]
    assert branches()[0] == "green-b"

    # Persistence: PR off leaves a checked Green disabled, and depth is kept.
    harness.act(board, "SET_PR_BOX", value=True)
    harness.act(board, "SET_GREEN_BOX", value=True)
    harness.act(board, "SET_RED_BOX", value=False)
    harness.act(board, "SET_PR_BOX", value=False)
    harness.wait_until(
        lambda: board.enabled("green_box") is False,
        message="the view to disable Green once PR is off",
    )
    assert read_parameters(board.tag_prefix)["GREEN"] == "1"
    dpg.set_value(board.tag("max_depth"), 6)
    expected = {"PR": "0", "GREEN": "1", "RED": "0", "MAX_DEPTH": "6"}
    read_parameters(board.tag_prefix)  # reads the depth field, as Capture does
    harness.settle()
    assert read_parameters(board.tag_prefix) == expected
    harness.board.save_graph()
    harness.settle()
    saved = json.loads(harness.graph_path.read_text(encoding="utf-8"))
    assert saved["members"][board.member_id]["parameters"] == expected

    # View the graph again: a fresh view reads the runner's parameters.
    harness.board.viewer.detach()
    harness.pump(2)
    harness.view_graph("graph")
    # The member keeps its id, so the rebuilt view has the same tags.
    harness.wait_until(
        lambda: board.member_id in harness.model.members and board.exists("green_box"),
        message="the Branch Selector view to be rebuilt",
    )
    restored = board
    assert read_parameters(restored.tag_prefix) == expected
    assert restored.enabled("green_box") is False
    assert restored.enabled("red_box") is False
