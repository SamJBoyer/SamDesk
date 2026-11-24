"""Branch Selector: PR / Green / Red filters, TARGET then WHEN, and the rename."""

from __future__ import annotations

import pytest
from samdesk_ui.cables import bind_graph, pin_tag

REPO = "https://github.com/acme/widgets"


def _stock(fake_gh) -> None:
    fake_gh.branches = ["main", "green-b", "red-b", "pending-b", "plain"]
    fake_gh.add_pull_request(11, head="green-b", mergeable=True, title="clean")
    fake_gh.add_pull_request(12, head="red-b", mergeable=False, title="stuck")
    fake_gh.add_pull_request(13, head="pending-b", mergeable=None, title="scoring")
    # A pull whose head the branch list has not returned yet.
    fake_gh.add_pull_request(14, head="extra-b", mergeable=True, title="unlisted")


def _node(monkeypatch):
    from branch_selector_app import BranchSelector

    monkeypatch.setattr(BranchSelector, "_connect_redis", lambda self: None)
    node = BranchSelector()
    node._root_tag = "gate"
    node._current_repo_url = REPO
    return node


def _names(node) -> list[str]:
    return [row.branch for row in node._visible()]


def test_every_checkbox_combination_filters_the_board(fake_gh, monkeypatch) -> None:
    _stock(fake_gh)
    node = _node(monkeypatch)
    node._fetch_once()

    assert _names(node) == ["main", "green-b", "red-b", "pending-b", "plain", "extra-b"]
    # Green and Red do nothing while PR is off, including through the API.
    assert node.set_green_box(True) is False
    assert node.set_red_box(True) is False
    assert node._green is False and node._red is False
    assert _names(node) == ["main", "green-b", "red-b", "pending-b", "plain", "extra-b"]

    node._pr = True
    assert _names(node) == ["green-b", "red-b", "pending-b", "extra-b"]
    pending = next(row for row in node._visible() if row.branch == "pending-b")
    assert pending.pr == 13 and pending.mergeable is None

    node._green = True
    assert _names(node) == ["green-b", "extra-b"]
    node._green = False
    node._red = True
    assert _names(node) == ["red-b"]
    node._green = True
    assert _names(node) == ["green-b", "red-b", "extra-b"]
    node._green = False
    node._red = False
    assert _names(node) == ["green-b", "red-b", "pending-b", "extra-b"]

    listed = {row["id"]: row for row in node.list_tickets()}
    assert listed["green-b"] == {
        "id": "green-b",
        "branch": "green-b",
        "pr": 11,
        "mergeable": True,
    }
    assert listed["pending-b"]["mergeable"] is None
    assert listed["red-b"]["pr"] == 12 and listed["red-b"]["mergeable"] is False


def test_a_click_broadcasts_target_then_when(fake_gh, monkeypatch) -> None:
    _stock(fake_gh)
    node = _node(monkeypatch)
    node._fetch_once()
    node._pr = True

    class Bus:
        def __init__(self) -> None:
            self.events: list[tuple] = []

        def write(self, pin, value) -> None:
            self.events.append(("write", pin, value))

        def emit(self, pin) -> None:
            self.events.append(("emit", pin))

    bus = Bus()
    bind_graph(bus)
    try:
        assert node.send_tickets("nope") is False
        assert node.send_tickets("green-b") is True
        assert node.send_tickets("main") is False  # hidden while PR is on
    finally:
        bind_graph(None)

    assert bus.events == [
        ("write", pin_tag("gate", "target", "out"), "green-b"),
        ("emit", pin_tag("gate", "when", "out")),
    ]


def test_a_second_poll_sends_the_etag_and_a_304_keeps_the_list(fake_gh, monkeypatch) -> None:
    fake_gh.etag = 'W/"board"'
    fake_gh.branches = ["main", "topic"]
    fake_gh.add_pull_request(4, head="topic", mergeable=True)
    node = _node(monkeypatch)
    node._fetch_once()
    assert node._branches == ["main", "topic"]
    assert "topic" in node._pulls
    pulls_before = [
        path for method, path, _query, _body in fake_gh.calls if "/pulls/" in path
    ]

    fake_gh.branches = ["main", "topic", "extra"]
    node._fetch_once()
    assert node._branches == ["main", "topic"]
    assert any(path.endswith("/branches") and match == 'W/"board"' for path, match in fake_gh.matches)
    assert any(path.endswith("/pulls") and match == 'W/"board"' for path, match in fake_gh.matches)
    pulls_after = [
        path for method, path, _query, _body in fake_gh.calls if "/pulls/" in path
    ]
    assert pulls_after == pulls_before


def test_a_rate_limit_keeps_the_board(fake_gh, monkeypatch) -> None:
    fake_gh.branches = ["main", "topic"]
    node = _node(monkeypatch)
    node._fetch_once()
    assert node._branches == ["main", "topic"]

    fake_gh.rate_limited = True
    fake_gh.branches = ["only"]
    node._fetch_once()
    assert node._branches == ["main", "topic"]
    queued = []
    while True:
        try:
            queued.append(node._ui_queue.get_nowait())
        except Exception:
            break
    assert any(item[0] == "status" and item[1] == "Rate limit exceeded" for item in queued)


@pytest.mark.canvas
def test_green_and_red_are_disabled_until_pr_is_on_and_a_click_fires(
    fake_gh, harness, monkeypatch
) -> None:
    import dearpygui.dearpygui as dpg
    from branch_selector_app import (
        list_tickets,
        poll_remote,
        read_parameters,
        set_green_box,
        set_pr_box,
        set_red_box,
    )

    from samdesk_contracts.chrome import STATUS_FAIL, STATUS_OK, STATUS_PENDING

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

    assert board.enabled("pr_box") is True
    assert board.enabled("green_box") is False
    assert board.enabled("red_box") is False
    assert set_green_box(board.tag_prefix, True) is False
    assert set_red_box(board.tag_prefix, True) is False
    assert read_parameters(board.tag_prefix)["GREEN"] == "0"
    # A click on the disabled box does not stick.
    board.click("green_box")
    assert read_parameters(board.tag_prefix)["GREEN"] == "0"

    poll_remote(board.tag_prefix)
    assert tuple(board.user_data("conn_light") or ())[:3] == STATUS_PENDING[:3]
    harness.wait_until(
        lambda: [row["branch"] for row in list_tickets(board.tag_prefix)]
        == ["main", "green-b", "red-b", "pending-b", "plain", "extra-b"],
        message="every branch to list",
    )
    harness.wait_until(
        lambda: tuple(board.user_data("conn_light") or ())[:3] == STATUS_OK[:3],
        message="connection lamp to go green",
    )

    assert set_pr_box(board.tag_prefix, True) is True
    assert board.enabled("green_box") is True
    assert board.enabled("red_box") is True
    assert read_parameters(board.tag_prefix)["PR"] == "1"
    assert [row["branch"] for row in list_tickets(board.tag_prefix)] == [
        "green-b",
        "red-b",
        "pending-b",
        "extra-b",
    ]

    assert set_green_box(board.tag_prefix, True) is True
    assert [row["id"] for row in list_tickets(board.tag_prefix)] == ["green-b", "extra-b"]
    assert set_green_box(board.tag_prefix, False) is True
    assert set_red_box(board.tag_prefix, True) is True
    assert [row["branch"] for row in list_tickets(board.tag_prefix)] == ["red-b"]
    assert set_green_box(board.tag_prefix, True) is True
    assert [row["branch"] for row in list_tickets(board.tag_prefix)] == [
        "green-b",
        "red-b",
        "extra-b",
    ]
    assert set_green_box(board.tag_prefix, False) is True
    assert set_red_box(board.tag_prefix, False) is True
    assert [row["mergeable"] for row in list_tickets(board.tag_prefix)] == [
        True,
        False,
        None,
        True,
    ]

    order: list[tuple] = []
    cables = harness.board.cables
    write = cables.write
    emit = cables.emit

    def wrapped_write(pin, value):
        if str(pin).endswith("target.out"):
            order.append(("target", value))
        return write(pin, value)

    def wrapped_emit(pin):
        if str(pin).endswith("when.out"):
            order.append(("when",))
        return emit(pin)

    monkeypatch.setattr(cables, "write", wrapped_write)
    monkeypatch.setattr(cables, "emit", wrapped_emit)
    button = next(
        suffix
        for suffix in board.suffixes()
        if suffix.startswith("branch_btn_") and board.user_data(suffix) == "green-b"
    )
    board.click(button)
    assert order[0] == ("target", "green-b")
    assert order[1] == ("when",)
    assert [row["branch"] for row in list_tickets(board.tag_prefix)][0] == "green-b"

    # Persistence: PR off leaves a checked Green disabled, and depth is kept.
    set_pr_box(board.tag_prefix, True)
    set_green_box(board.tag_prefix, True)
    set_red_box(board.tag_prefix, False)
    set_pr_box(board.tag_prefix, False)
    assert board.enabled("green_box") is False
    assert read_parameters(board.tag_prefix)["GREEN"] == "1"
    dpg.set_value(board.tag("max_depth"), 6)
    harness.board.save_graph()
    harness.load_graph(harness.model.path)
    restored = harness.driver_for("BranchSelector")
    assert read_parameters(restored.tag_prefix) == {
        "PR": "0",
        "GREEN": "1",
        "RED": "0",
        "MAX_DEPTH": "6",
    }
    assert restored.enabled("green_box") is False
    assert restored.enabled("red_box") is False
    assert read_parameters(restored.tag_prefix)["GREEN"] == "1"
