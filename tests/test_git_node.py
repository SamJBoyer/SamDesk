"""Git node: GIT source pin broadcasts a repo URL onto cabled sinks."""

from __future__ import annotations

import pytest
from megadesk_contracts.cables import pin_tag
from megadesk_contracts.chrome import STATUS_LIVE, STATUS_WARN

pytestmark = pytest.mark.canvas

GIT_URL = "https://github.com/acme/widgets"


def _link_git(harness, source, sink) -> None:
    src = pin_tag(source.tag_prefix, "git", "out")
    dst = pin_tag(sink.tag_prefix, "git", "in")
    harness.engine.on_link("graph_editor", (src, dst))


def test_catalog_offers_git(harness) -> None:
    from engine.megadesk_registry import all_fe_specs

    specs = {spec.name: spec for spec in all_fe_specs()}
    assert "git" in specs
    assert specs["git"].native_graph is True
    assert specs["git"].backends == ()


def test_git_node_hosts_url_light_and_source_pin(harness) -> None:
    git = harness.drop("git")
    assert git.exists("git_url")
    assert git.exists("conn_light")
    assert git.exists("git.out")


def test_git_pins_accept_a_match_and_refuse_work(harness) -> None:
    git = harness.drop("git")
    dispatcher = harness.drop("work_dispatcher")
    factory = harness.drop("cloud_factory")
    src = pin_tag(git.tag_prefix, "git", "out")
    git_in = pin_tag(dispatcher.tag_prefix, "git", "in")
    work_in = pin_tag(factory.tag_prefix, "work", "in")

    assert dispatcher.exists("git.in")
    assert harness.drop("pr_manager").exists("git.in")
    assert harness.drop("auto_integrate").exists("git.in")
    harness.engine.on_link("graph_editor", (src, git_in))
    assert harness.engine.cables.connected(git_in)
    assert "linked" in harness.engine.cables.last_note

    before = len(harness.engine.cables.links)
    harness.engine.on_link("graph_editor", (src, work_in))
    assert len(harness.engine.cables.links) == before
    assert not harness.engine.cables.connected(work_in)
    assert "blocked" in harness.engine.cables.last_note


def test_git_source_feeds_every_cabled_sink(fake_gh, harness) -> None:
    git = harness.drop("git")
    dispatcher = harness.drop("work_dispatcher")
    manager = harness.drop("pr_manager")
    splice = harness.drop("auto_integrate")
    git.type_into("git_url", GIT_URL)
    _link_git(harness, git, dispatcher)
    _link_git(harness, git, manager)
    _link_git(harness, git, splice)

    def _fed() -> bool:
        return (
            dispatcher.get("git_url") == GIT_URL
            and manager.get("git_url") == GIT_URL
            and splice.get("git_url") == GIT_URL
        )

    harness.wait_until(_fed, message="cabled sinks to take the GIT URL")
    assert not dispatcher.enabled("git_url")
    assert not manager.enabled("git_url")
    assert not splice.enabled("git_url")
    assert harness.engine.cables.values.get(pin_tag(git.tag_prefix, "git", "out")) == GIT_URL

    harness.wait_until(
        lambda: dispatcher.get("status_text").startswith("Connected"),
        message="WorkDispatcher to poll the cabled repo",
    )


def test_git_lamp_tracks_repo_reachability(fake_gh, harness) -> None:
    git = harness.drop("git")
    git.type_into("git_url", GIT_URL)

    def color():
        return tuple(git.user_data("conn_light") or ())

    harness.wait_until(
        lambda: color()[:3] == STATUS_LIVE[:3],
        message="git lamp to go live on a reachable repo",
    )

    fake_gh.repo_error = "Not Found"
    harness.wait_until(
        lambda: color()[:3] == STATUS_WARN[:3],
        message="git lamp to warn when the remote fails",
    )
