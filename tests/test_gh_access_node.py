"""GH Access Node: REPO output broadcasts a repo URL; TARGET broadcasts a branch."""

from __future__ import annotations

import pytest
from conftest import signal_poll
from samdesk_ui.cables import pin_tag
from samdesk_contracts.chrome import (
    CONNECTION_LAMP_TIP,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_PENDING,
)

pytestmark = pytest.mark.canvas

GIT_URL = "https://github.com/acme/widgets"


def _link_git(harness, output, input) -> None:
    src = pin_tag(output.tag_prefix, "repo", "out")
    dst = pin_tag(input.tag_prefix, "repo", "in")
    harness.board.on_link("graph_editor", (src, dst))


def _tip_text(tag: str) -> str:
    import dearpygui.dearpygui as dpg

    named = f"{tag}::tip_text"
    if dpg.does_item_exist(named):
        return str(dpg.get_value(named))
    parent = f"{tag}::tip"
    for child in dpg.get_item_children(parent, 1) or []:
        value = dpg.get_value(child)
        if value:
            return str(value)
    raise AssertionError(f"no tooltip on {tag}")


def test_connection_lamps_share_one_legend(harness) -> None:
    """Git, the dispatcher, merge, and branch use one lamp language. No git sink, no grey."""
    git = harness.drop("GhAccessNode")
    dispatcher = harness.drop("IssueSelector")
    merge = harness.drop("MergeResolver")
    branch = harness.drop("BranchSelector")

    git_tip = _tip_text(f"{git.tag_prefix}::conn_light_dl::hover")
    dispatcher_tip = _tip_text(f"{dispatcher.tag_prefix}::conn_light_dl::hover")
    merge_tip = _tip_text(f"{merge.tag_prefix}::conn_light_dl::hover")
    branch_tip = _tip_text(f"{branch.tag_prefix}::conn_light_dl::hover")

    assert git_tip == CONNECTION_LAMP_TIP
    assert dispatcher_tip == CONNECTION_LAMP_TIP
    assert merge_tip.startswith(CONNECTION_LAMP_TIP)
    assert branch_tip == CONNECTION_LAMP_TIP
    for tip in (git_tip, dispatcher_tip, merge_tip, branch_tip):
        assert "git sink" not in tip.lower()
        assert "grey" not in tip.lower()
        assert "orange" not in tip.lower()
    # A fresh node has no remote yet. The lamp is red, not missing.
    for node in (git, dispatcher, merge, branch):
        assert tuple(node.user_data("conn_light") or ())[:3] == STATUS_FAIL[:3]


def test_catalog_offers_git(harness) -> None:
    from samdesk_canvas.board.samdesk_registry import all_fe_specs

    specs = {spec.name: spec for spec in all_fe_specs()}
    assert "GhAccessNode" in specs
    assert specs["GhAccessNode"].native_graph is True
    assert specs["GhAccessNode"].backends == ()


def test_gh_access_node_hosts_url_light_and_output_pin(harness) -> None:
    git = harness.drop("GhAccessNode")
    assert git.exists("git_url")
    assert git.exists("branch")
    assert git.exists("conn_light")
    assert git.exists("repo.out")
    assert git.exists("target.out")
    assert not git.exists("gh.out")


def test_git_pins_accept_a_match_and_refuse_work(harness) -> None:
    git = harness.drop("GhAccessNode")
    dispatcher = harness.drop("IssueSelector")
    factory = harness.drop("CursorCloudFactory")
    src = pin_tag(git.tag_prefix, "repo", "out")
    git_in = pin_tag(dispatcher.tag_prefix, "repo", "in")
    work_in = pin_tag(factory.tag_prefix, "task", "in")

    assert dispatcher.exists("repo.in")
    assert not dispatcher.exists("gh.in")
    assert harness.drop("MergeResolver").exists("repo.in")
    assert harness.drop("BranchSelector").exists("repo.in")
    assert harness.drop("IssueBuilder").exists("repo.in")
    harness.board.on_link("graph_editor", (src, git_in))
    assert harness.board.cables.connected(git_in)
    assert "linked" in harness.board.cables.last_note

    before = len(harness.board.cables.links)
    harness.board.on_link("graph_editor", (src, work_in))
    assert len(harness.board.cables.links) == before
    assert not harness.board.cables.connected(work_in)
    assert "blocked" in harness.board.cables.last_note


def test_git_output_feeds_every_cabled_input(fake_gh, harness, redis_client) -> None:
    git = harness.drop("GhAccessNode")
    dispatcher = harness.drop("IssueSelector")
    splice = harness.drop("MergeResolver")
    git.type_into("git_url", GIT_URL)
    _link_git(harness, git, dispatcher)
    _link_git(harness, git, splice)
    signal_poll(dispatcher)
    signal_poll(splice)

    assert not dispatcher.exists("git_url")
    assert not splice.exists("git_url")
    assert harness.board.cables.values.get(pin_tag(git.tag_prefix, "repo", "out")) == GIT_URL

    def _fed() -> bool:
        return (
            "Connected" in dispatcher.get("status_text")
            and splice.get("status_text").startswith("Connected")
        )

    harness.wait_until(_fed, message="cabled inputs to poll the repo URL")


def test_git_dropped_while_zoomed_matches_the_board(harness) -> None:
    """A node built after the wheel zoom still uses layout scale, not 1x."""
    import dearpygui.dearpygui as dpg
    from samdesk_ui.layout import LAMP, LAMP_RADIUS, fit_width
    from samdesk_ui.zoom import scaled_size

    harness.board.zoom_by(1, origin=(800.0, 600.0))
    zoom = harness.board.zoom
    git = harness.drop("GhAccessNode")

    width = dpg.get_item_configuration(f"{git.tag_prefix}::git_url")["width"]
    radius = dpg.get_item_configuration(f"{git.tag_prefix}::conn_light")["radius"]
    assert width == scaled_size(fit_width(LAMP), zoom)
    assert radius == pytest.approx(LAMP_RADIUS * zoom)


def test_set_gh_url_sets_the_field_and_reports_the_lamp(harness) -> None:
    from gh_access_app import get_remote_status, set_gh_url

    git = harness.drop("GhAccessNode")
    assert get_remote_status(git.tag_prefix) == "idle"
    assert get_remote_status("missing") == ""

    set_gh_url(git.tag_prefix, f"  {GIT_URL}  ")
    assert git.get("git_url") == GIT_URL
    assert get_remote_status(git.tag_prefix) == "checking"
    assert harness.board.cables.values.get(pin_tag(git.tag_prefix, "repo", "out")) == GIT_URL

    set_gh_url(git.tag_prefix, "   ")
    assert git.get("git_url") == ""
    assert get_remote_status(git.tag_prefix) == "idle"


def test_git_enter_paints_pending_before_the_check(harness) -> None:
    """Red means unreachable. Enter has not checked yet, so the lamp is pending."""
    from gh_access_app import get_remote_status

    git = harness.drop("GhAccessNode")

    def color():
        return tuple(git.user_data("conn_light") or ())

    git.type_into("git_url", GIT_URL)
    assert color()[:3] == STATUS_PENDING[:3]
    assert get_remote_status(git.tag_prefix) == "checking"

    git.type_into("git_url", "   ")
    assert color()[:3] == STATUS_FAIL[:3]
    assert get_remote_status(git.tag_prefix) == "idle"


def test_git_lamp_tracks_repo_reachability(fake_gh, harness) -> None:
    from gh_access_app import get_remote_status

    git = harness.drop("GhAccessNode")
    git.type_into("git_url", GIT_URL)

    def color():
        return tuple(git.user_data("conn_light") or ())

    harness.wait_until(
        lambda: color()[:3] == STATUS_OK[:3],
        message="git lamp to go green on a reachable repo",
    )
    assert get_remote_status(git.tag_prefix) == "reachable"

    fake_gh.repo_error = "Not Found"
    harness.wait_until(
        lambda: color()[:3] == STATUS_FAIL[:3],
        message="git lamp to go red when the remote fails",
    )
    assert get_remote_status(git.tag_prefix) == "unreachable"


def _items(node, suffix: str) -> list[str]:
    import dearpygui.dearpygui as dpg

    return list(dpg.get_item_configuration(node.tag(suffix)).get("items") or [])


def test_branch_list_follows_the_url_and_the_choice_is_saved(fake_gh, harness) -> None:
    """The dropdown lists the repo's branches. The choice is BRANCH and the TARGET pin."""
    from gh_access_app import read_parameters

    fake_gh.branches = ["dev", "main"]
    git = harness.drop("GhAccessNode")
    git.type_into("git_url", GIT_URL)
    harness.wait_until(lambda: _items(git, "branch") == ["dev", "main"], message="branches to list")
    assert fake_gh.branch_lists >= 1

    git.select("branch", "dev")
    assert harness.board.cables.values.get(pin_tag(git.tag_prefix, "target", "out")) == "dev"
    assert read_parameters(git.tag_prefix) == {"GIT_URL": GIT_URL, "BRANCH": "dev"}

    harness.board.save_graph()
    harness.load_graph(harness.model.path)
    restored = harness.driver_for("GhAccessNode")
    assert restored.get("git_url") == GIT_URL
    assert restored.get("branch") == "dev"
    assert harness.board.cables.values.get(pin_tag(restored.tag_prefix, "target", "out")) == "dev"

    fake_gh.branches = ["topic"]
    restored.type_into("git_url", "https://github.com/acme/other")
    assert restored.get("branch") == ""
    harness.wait_until(
        lambda: _items(restored, "branch") == ["topic"],
        message="branch list to follow the new url",
    )
    assert harness.board.cables.values.get(pin_tag(restored.tag_prefix, "target", "out")) == ""


def test_repo_broadcast_reaches_every_former_gh_input(fake_gh, harness, redis_client) -> None:
    from samdesk_ui.cables import connected_repo
    from branch_selector_app import poll_remote as poll_tests

    git = harness.drop("GhAccessNode")
    dispatcher = harness.drop("IssueSelector")
    splice = harness.drop("MergeResolver")
    tests = harness.drop("BranchSelector")
    builder = harness.drop("IssueBuilder")
    git.type_into("git_url", GIT_URL)
    for input in (dispatcher, splice, tests, builder):
        _link_git(harness, git, input)
    harness.pump(1)
    for input in (dispatcher, splice, tests, builder):
        assert connected_repo(input.tag_prefix) == GIT_URL

    signal_poll(dispatcher)
    signal_poll(splice)
    poll_tests(tests.tag_prefix)

    def _fed() -> bool:
        return (
            "Connected" in dispatcher.get("status_text")
            and splice.get("status_text").startswith("Connected")
            and tests.get("status_text").startswith("Connected")
        )

    harness.wait_until(_fed, message="each former gh input to read the repo url")


def test_a_saved_gh_cable_seats_on_repo(harness, tmp_path, fake_gh) -> None:
    """A graph that still says kind gh, on pins named gh, opens on the repo pins."""
    import json

    fake_gh.branches = ["dev", "main"]
    path = tmp_path / "old-gh.json"
    path.write_text(
        json.dumps(
            {
                "members": {
                    "git-1": {
                        "member_id": "git-1",
                        "type": "samdesk",
                        "node_name": "GhAccessNode",
                        "position": [40.0, 40.0],
                        "parameters": {"GIT_URL": GIT_URL, "BRANCH": "dev"},
                        "data": {"node_name": "GhAccessNode"},
                    },
                    "td-1": {
                        "member_id": "td-1",
                        "type": "samdesk",
                        "node_name": "IssueSelector",
                        "position": [400.0, 40.0],
                        "parameters": {},
                        "data": {"node_name": "IssueSelector"},
                    },
                },
                "connections": [
                    {
                        "src": {"member_id": "git-1", "name": "gh", "role": "out"},
                        "dst": {"member_id": "td-1", "name": "gh", "role": "in"},
                        "kind": "gh",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    harness.load_graph(path)
    git = harness.driver_for("GhAccessNode")
    input = harness.driver_for("IssueSelector")
    assert git.exists("repo.out") and not git.exists("gh.out")
    assert input.exists("repo.in") and not input.exists("gh.in")
    assert harness.board.cables.connected(pin_tag(input.tag_prefix, "repo", "in"))
    assert harness.model.connections[0]["kind"] == "repo"
    assert git.get("branch") == "dev"
    assert harness.board.cables.values.get(pin_tag(git.tag_prefix, "target", "out")) == "dev"


def test_leaving_the_url_field_after_an_edit_applies_it(fake_gh, harness) -> None:
    """Typed, then clicked away: the URL applies like Enter. An unchanged URL is not re-applied."""
    import dearpygui.dearpygui as dpg
    from gh_access_app import _LIVE, get_remote_status

    git = harness.drop("GhAccessNode")
    node = _LIVE[git.tag_prefix]
    registry = node._url_handlers
    assert registry is not None and dpg.does_item_exist(registry)

    git.set("git_url", GIT_URL)  # edited, no Enter
    assert get_remote_status(git.tag_prefix) == "idle"
    node._on_url_left()
    assert get_remote_status(git.tag_prefix) == "checking"
    assert harness.board.cables.values.get(pin_tag(git.tag_prefix, "repo", "out")) == GIT_URL

    harness.wait_until(lambda: get_remote_status(git.tag_prefix) == "reachable", message="lamp green")
    etag_calls = len(fake_gh.calls)
    node._on_url_left()  # same text: no reset, no new status
    assert get_remote_status(git.tag_prefix) == "reachable"
    assert len(fake_gh.calls) >= etag_calls


def test_capture_takes_the_url_field_as_typed(harness) -> None:
    """Graph and module save read the field's text even when no Enter or blur applied it."""
    from gh_access_app import read_parameters

    git = harness.drop("GhAccessNode")
    git.set("git_url", GIT_URL)
    assert read_parameters(git.tag_prefix)["GIT_URL"] == GIT_URL
