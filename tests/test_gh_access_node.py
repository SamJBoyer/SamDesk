"""GH Access Node: GH source pin broadcasts a repo URL onto cabled sinks."""

from __future__ import annotations

import pytest
from conftest import signal_poll
from samdesk_contracts.cables import pin_tag
from samdesk_contracts.chrome import MUTED, STATUS_FAIL, STATUS_OK, STATUS_PENDING

pytestmark = pytest.mark.canvas

GIT_URL = "https://github.com/acme/widgets"


def _link_git(harness, source, sink) -> None:
    src = pin_tag(source.tag_prefix, "gh", "out")
    dst = pin_tag(sink.tag_prefix, "gh", "in")
    harness.board.on_link("graph_editor", (src, dst))


def test_catalog_offers_git(harness) -> None:
    from engine.samdesk_registry import all_fe_specs

    specs = {spec.name: spec for spec in all_fe_specs()}
    assert "GhAccessNode" in specs
    assert specs["GhAccessNode"].native_graph is True
    assert specs["GhAccessNode"].backends == ()


def test_gh_access_node_hosts_url_light_and_source_pin(harness) -> None:
    git = harness.drop("GhAccessNode")
    assert git.exists("git_url")
    assert git.exists("conn_light")
    assert git.exists("gh.out")


def test_git_pins_accept_a_match_and_refuse_work(harness) -> None:
    git = harness.drop("GhAccessNode")
    dispatcher = harness.drop("TicketDispatcher")
    factory = harness.drop("CursorCloudFactory")
    src = pin_tag(git.tag_prefix, "gh", "out")
    git_in = pin_tag(dispatcher.tag_prefix, "gh", "in")
    work_in = pin_tag(factory.tag_prefix, "where", "in")

    assert dispatcher.exists("gh.in")
    assert harness.drop("MergeResolver").exists("gh.in")
    assert harness.drop("IssueBuilder").exists("gh.in")
    harness.board.on_link("graph_editor", (src, git_in))
    assert harness.board.cables.connected(git_in)
    assert "linked" in harness.board.cables.last_note

    before = len(harness.board.cables.links)
    harness.board.on_link("graph_editor", (src, work_in))
    assert len(harness.board.cables.links) == before
    assert not harness.board.cables.connected(work_in)
    assert "blocked" in harness.board.cables.last_note


def test_git_source_feeds_every_cabled_sink(fake_gh, harness, redis_client) -> None:
    git = harness.drop("GhAccessNode")
    dispatcher = harness.drop("TicketDispatcher")
    splice = harness.drop("MergeResolver")
    git.type_into("git_url", GIT_URL)
    _link_git(harness, git, dispatcher)
    _link_git(harness, git, splice)
    signal_poll(dispatcher)
    signal_poll(splice)

    assert not dispatcher.exists("git_url")
    assert not splice.exists("git_url")
    assert harness.board.cables.values.get(pin_tag(git.tag_prefix, "gh", "out")) == GIT_URL

    def _fed() -> bool:
        return (
            dispatcher.get("status_text").startswith("Connected")
            and splice.get("status_text").startswith("Connected")
        )

    harness.wait_until(_fed, message="cabled sinks to poll the gh URL")


def test_git_dropped_while_zoomed_matches_the_board(harness) -> None:
    """A node built after the wheel zoom still uses layout scale, not 1x."""
    import dearpygui.dearpygui as dpg
    from samdesk_contracts.layout import LAMP, LAMP_RADIUS, fit_width
    from samdesk_contracts.zoom import scaled_size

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
    assert harness.board.cables.values.get(pin_tag(git.tag_prefix, "gh", "out")) == GIT_URL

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
    assert color()[:3] == MUTED[:3]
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
