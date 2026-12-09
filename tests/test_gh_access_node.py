"""GH Access Node view: REPO output broadcasts a repo URL; TARGET broadcasts a branch.

The canvas is a viewer of an in-process graph runner (``harness``). The model's
poll, branch list and lamp logic is headless in ``test_github_source_models``;
the canvas tests here keep the view: widgets, the lamp, cables, and edits
reaching the runner. ``test_a_saved_gh_cable_seats_on_repo`` opens a legacy
graph file in a headless graph runner (Redis, no Dear PyGui).
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid

import pytest
from conftest import signal_poll
from samdesk_ui.cables import pin_tag
from samdesk_contracts.chrome import (
    CONNECTION_LAMP_TIP,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_PENDING,
)

GIT_URL = "https://github.com/acme/widgets"


@pytest.fixture
def held_checks(monkeypatch):
    """Hold every repo check in the runner until the test ends, so the lamp stays pending."""
    import gh_access_model

    gate = threading.Event()
    real = gh_access_model._fetch

    def held(*args):
        gate.wait(10)
        return real(*args)

    monkeypatch.setattr(gh_access_model, "_fetch", held)
    yield gate
    gate.set()


def _link_git(harness, output, input) -> None:
    src = pin_tag(output.tag_prefix, "repo", "out")
    dst = pin_tag(input.tag_prefix, "repo", "in")
    harness.board.on_link("graph_editor", (src, dst))
    harness.settle()


def _type_url(harness, git, url: str) -> None:
    git.type_into("git_url", url)
    harness.settle()


def _status(harness, git) -> str:
    return harness.act(git, "get_remote_status")


def _out(harness, git, pin: str):
    return harness.board.cables.values.get(pin_tag(git.tag_prefix, pin, "out"))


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


@pytest.mark.canvas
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


@pytest.mark.canvas
def test_catalog_offers_git(harness) -> None:
    from samdesk_canvas.board.samdesk_registry import all_fe_specs

    specs = {spec.name: spec for spec in all_fe_specs()}
    assert "GhAccessNode" in specs
    assert specs["GhAccessNode"].native_graph is True
    assert specs["GhAccessNode"].backends == ()


@pytest.mark.canvas
def test_gh_access_node_hosts_url_light_and_output_pin(harness) -> None:
    git = harness.drop("GhAccessNode")
    assert git.exists("git_url")
    assert git.exists("branch")
    assert git.exists("conn_light")
    assert git.exists("repo.out")
    assert git.exists("target.out")
    assert not git.exists("gh.out")


@pytest.mark.canvas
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
    harness.settle()
    assert harness.board.cables.connected(git_in)
    assert "linked" in harness.board.cables.last_note

    before = len(harness.board.cables.links)
    harness.board.on_link("graph_editor", (src, work_in))
    harness.settle()
    assert len(harness.board.cables.links) == before
    assert not harness.board.cables.connected(work_in)
    assert "blocked" in harness.board.cables.last_note


@pytest.mark.canvas
def test_git_output_feeds_every_cabled_input(fake_gh, harness, redis_client) -> None:
    git = harness.drop("GhAccessNode")
    dispatcher = harness.drop("IssueSelector")
    splice = harness.drop("MergeResolver")
    _type_url(harness, git, GIT_URL)
    _link_git(harness, git, dispatcher)
    _link_git(harness, git, splice)
    signal_poll(dispatcher, harness)
    signal_poll(splice, harness)

    assert not dispatcher.exists("git_url")
    assert not splice.exists("git_url")
    assert _out(harness, git, "repo") == GIT_URL

    def _fed() -> bool:
        return (
            "Connected" in dispatcher.get("status_text")
            and splice.get("status_text").startswith("Connected")
        )

    harness.wait_until(_fed, message="cabled inputs to poll the repo URL")


@pytest.mark.canvas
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


@pytest.mark.canvas
def test_set_gh_url_sets_the_field_and_reports_the_lamp(harness, held_checks) -> None:
    from gh_access_app import get_remote_status

    git = harness.drop("GhAccessNode")
    assert _status(harness, git) == "idle"
    assert get_remote_status("missing") == ""

    harness.act(git, "set_gh_url", url=f"  {GIT_URL}  ")
    assert _status(harness, git) == "checking"
    harness.wait_until(
        lambda: git.get("git_url") == GIT_URL and _out(harness, git, "repo") == GIT_URL,
        message="the trimmed URL in the field and on the repo pin",
    )

    harness.act(git, "set_gh_url", url="   ")
    harness.wait_until(lambda: git.get("git_url") == "", message="the field to clear")
    assert _status(harness, git) == "idle"


@pytest.mark.canvas
def test_git_enter_paints_pending_before_the_check(harness, held_checks) -> None:
    """Red means unreachable. Enter has not checked yet, so the lamp is pending."""
    git = harness.drop("GhAccessNode")

    def color():
        return tuple(git.user_data("conn_light") or ())

    _type_url(harness, git, GIT_URL)
    harness.wait_until(lambda: color()[:3] == STATUS_PENDING[:3], message="the lamp to show pending")
    assert _status(harness, git) == "checking"

    _type_url(harness, git, "   ")
    harness.wait_until(lambda: color()[:3] == STATUS_FAIL[:3], message="the lamp to go red")
    assert _status(harness, git) == "idle"


@pytest.mark.canvas
def test_git_lamp_tracks_repo_reachability(fake_gh, harness) -> None:
    git = harness.drop("GhAccessNode")
    _type_url(harness, git, GIT_URL)

    def color():
        return tuple(git.user_data("conn_light") or ())

    harness.wait_until(
        lambda: color()[:3] == STATUS_OK[:3],
        message="git lamp to go green on a reachable repo",
    )
    assert _status(harness, git) == "reachable"

    fake_gh.repo_error = "Not Found"
    harness.wait_until(
        lambda: color()[:3] == STATUS_FAIL[:3],
        message="git lamp to go red when the remote fails",
    )
    assert _status(harness, git) == "unreachable"


def _items(node, suffix: str) -> list[str]:
    import dearpygui.dearpygui as dpg

    return list(dpg.get_item_configuration(node.tag(suffix)).get("items") or [])


@pytest.mark.canvas
def test_branch_list_follows_the_url_and_the_choice_is_saved(fake_gh, harness) -> None:
    """The dropdown lists the repo's branches. The choice is BRANCH and the TARGET pin."""
    from gh_access_app import read_parameters

    fake_gh.branches = ["dev", "main"]
    git = harness.drop("GhAccessNode")
    _type_url(harness, git, GIT_URL)
    harness.wait_until(lambda: _items(git, "branch") == ["dev", "main"], message="branches to list")
    assert fake_gh.branch_lists >= 1

    git.select("branch", "dev")
    harness.wait_until(lambda: _out(harness, git, "target") == "dev", message="the branch on the target pin")
    assert read_parameters(git.tag_prefix) == {"GIT_URL": GIT_URL, "BRANCH": "dev"}

    # Graph > Save: the runner writes the choice into the graph file.
    harness.board.save_graph()
    harness.settle()
    saved = json.loads(harness.graph_path.read_text(encoding="utf-8"))
    assert saved["members"][git.member_id]["parameters"] == {"GIT_URL": GIT_URL, "BRANCH": "dev"}

    fake_gh.branches = ["topic"]
    _type_url(harness, git, "https://github.com/acme/other")
    harness.wait_until(lambda: git.get("branch") == "", message="the branch to clear")
    harness.wait_until(
        lambda: _items(git, "branch") == ["topic"],
        message="branch list to follow the new url",
    )
    assert _out(harness, git, "target") == ""


@pytest.mark.canvas
def test_repo_broadcast_reaches_every_former_gh_input(fake_gh, harness, redis_client) -> None:
    from samdesk_ui.cables import connected_repo

    git = harness.drop("GhAccessNode")
    dispatcher = harness.drop("IssueSelector")
    splice = harness.drop("MergeResolver")
    tests = harness.drop("BranchSelector")
    builder = harness.drop("IssueBuilder")
    _type_url(harness, git, GIT_URL)
    for input in (dispatcher, splice, tests, builder):
        _link_git(harness, git, input)
    harness.pump(1)
    for input in (dispatcher, splice, tests, builder):
        assert connected_repo(input.tag_prefix) == GIT_URL

    for input in (dispatcher, splice, tests):
        signal_poll(input, harness)

    def _fed() -> bool:
        return (
            "Connected" in dispatcher.get("status_text")
            and splice.get("status_text").startswith("Connected")
            and tests.get("status_text").startswith("Connected")
        )

    harness.wait_until(_fed, message="each former gh input to read the repo url")


def test_a_saved_gh_cable_seats_on_repo(tmp_path, monkeypatch, fake_gh, redis_client) -> None:
    """A graph that still says kind gh, on pins named gh, runs on the repo pins."""
    from samdesk_runtime.runner import GraphRunner

    fake_gh.branches = ["dev", "main"]
    graphs = tmp_path / "graphs"
    graphs.mkdir()
    monkeypatch.setenv("SAMDESK_GRAPHS_ROOT", str(graphs))
    (graphs / "old-gh.json").write_text(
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
    runner = GraphRunner(
        "old-gh",
        runner_id=uuid.uuid4().hex,
        redis_url=os.environ["REDIS_URL"],
        graphs_root=graphs,
        supervisor_grace=None,
        hard_exit=False,
    )
    runner.open()
    serving = threading.Thread(target=runner.serve, daemon=True)
    serving.start()
    try:
        (cable,) = runner.document_payload()["connections"]
        assert cable["kind"] == "repo"
        assert cable["src"] == {"member_id": "git-1", "name": "repo", "role": "out"}
        assert cable["dst"] == {"member_id": "td-1", "name": "repo", "role": "in"}
        assert runner.host.snapshot("git-1")["outputs"] == {"repo": GIT_URL, "target": "dev"}
        deadline = time.monotonic() + 10
        while runner.host.snapshot("git-1")["state"]["status"] != "reachable":
            assert time.monotonic() < deadline, "the legacy graph's repo check never answered"
            time.sleep(0.05)
        assert runner.host.snapshot("git-1")["state"]["branch"] == "dev"
    finally:
        runner.scheduler.stop()
        serving.join(timeout=5)
        runner.close()


@pytest.mark.canvas
def test_leaving_the_url_field_after_an_edit_applies_it(fake_gh, harness) -> None:
    """Typed, then clicked away: the URL applies like Enter. An unchanged URL is not re-applied."""
    import dearpygui.dearpygui as dpg
    from gh_access_app import _LIVE

    git = harness.drop("GhAccessNode")
    node = _LIVE[git.tag_prefix]
    registry = node._url_handlers
    assert registry is not None and dpg.does_item_exist(registry)

    git.set("git_url", GIT_URL)  # edited, no Enter
    harness.settle()
    assert _status(harness, git) == "idle"
    node._on_url_left()
    harness.settle()
    harness.wait_until(lambda: _out(harness, git, "repo") == GIT_URL, message="the URL on the repo pin")
    assert harness.live_model(git).state()["url"] == GIT_URL

    harness.wait_until(lambda: _status(harness, git) == "reachable", message="lamp green")
    node._on_url_left()  # same text: no reset, no new status
    harness.settle()
    assert _status(harness, git) == "reachable"


@pytest.mark.canvas
def test_capture_takes_the_url_field_as_typed(harness) -> None:
    """Graph and module save read the field's text even when no Enter or blur applied it."""
    from gh_access_app import read_parameters

    git = harness.drop("GhAccessNode")
    git.set("git_url", GIT_URL)
    assert read_parameters(git.tag_prefix)["GIT_URL"] == GIT_URL
