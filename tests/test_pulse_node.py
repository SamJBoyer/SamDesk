"""Pulse node: WILDCARD timer/tap. Incoming WILDCARD calls PULSE."""

from __future__ import annotations

import pytest
from megadesk_contracts.cables import pin_tag

pytestmark = pytest.mark.canvas


def _link_wildcard(harness, source, sink) -> None:
    src = pin_tag(source.tag_prefix, "wildcard", "out")
    dst = pin_tag(sink.tag_prefix, "wildcard", "in")
    harness.engine.on_link("graph_editor", (src, dst))


def test_catalog_offers_pulse(harness) -> None:
    from engine.megadesk_registry import all_fe_specs

    specs = {spec.name: spec for spec in all_fe_specs()}
    assert "pulse" in specs
    assert specs["pulse"].native_graph is True
    assert specs["pulse"].backends == ()
    assert specs["pulse"].parameters == ("TIMER_SEC", "TIMER_ON")


def test_pulse_hosts_timer_pad_and_wildcard_pins(harness) -> None:
    node = harness.drop("pulse")
    assert node.exists("timer_on")
    assert node.exists("timer")
    assert node.exists("pulse")
    assert node.exists("wildcard.in")
    assert node.exists("wildcard.out")


def test_wildcard_pins_accept_a_match_and_refuse_git(harness) -> None:
    node = harness.drop("pulse")
    other = harness.drop("pulse")
    git = harness.drop("git")
    src = pin_tag(node.tag_prefix, "wildcard", "out")
    other_in = pin_tag(other.tag_prefix, "wildcard", "in")
    git_out = pin_tag(git.tag_prefix, "git", "out")
    node_in = pin_tag(node.tag_prefix, "wildcard", "in")

    harness.engine.on_link("graph_editor", (src, other_in))
    assert harness.engine.cables.connected(other_in)
    assert "linked" in harness.engine.cables.last_note

    before = len(harness.engine.cables.links)
    harness.engine.on_link("graph_editor", (git_out, node_in))
    assert len(harness.engine.cables.links) == before
    assert not harness.engine.cables.connected(node_in)
    assert "blocked" in harness.engine.cables.last_note


def test_pad_emits_on_wildcard_and_calls_the_cabled_sink(harness) -> None:
    source = harness.drop("pulse")
    sink = harness.drop("pulse")
    _link_wildcard(harness, source, sink)

    source.click("pulse")
    out = pin_tag(sink.tag_prefix, "wildcard", "out")
    assert harness.engine.cables.values.get(out) == 1.0


def test_public_pulse_emits_on_the_source(harness) -> None:
    from pulse_app import pulse as fire

    node = harness.drop("pulse")
    fire(node.tag_prefix)
    out = pin_tag(node.tag_prefix, "wildcard", "out")
    assert harness.engine.cables.values.get(out) == 1.0


def test_timer_fires_pulse_after_the_interval(harness) -> None:
    node = harness.drop("pulse")
    node.set("timer", 0.1)
    node.set("timer_on", True)
    out = pin_tag(node.tag_prefix, "wildcard", "out")
    harness.engine.cables.tick(0.12)
    assert harness.engine.cables.values.get(out) == 1.0
