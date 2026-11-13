"""Pulse node: WHEN timer/tap. Incoming WHEN calls PULSE."""

from __future__ import annotations

import pytest
from samdesk_ui.cables import pin_tag

pytestmark = pytest.mark.canvas


def _link_when(harness, source, sink) -> None:
    src = pin_tag(source.tag_prefix, "when", "out")
    dst = pin_tag(sink.tag_prefix, "when", "in")
    harness.board.on_link("graph_editor", (src, dst))


def test_catalog_offers_pulse(harness) -> None:
    from samdesk_canvas.board.samdesk_registry import all_fe_specs

    specs = {spec.name: spec for spec in all_fe_specs()}
    assert "Pulse" in specs
    assert specs["Pulse"].native_graph is True
    assert specs["Pulse"].backends == ()
    assert specs["Pulse"].parameters == ("TIMER_SEC", "TIMER_ON")


def test_pulse_hosts_timer_pad_and_when_pins(harness) -> None:
    node = harness.drop("Pulse")
    assert node.exists("timer_on")
    assert node.exists("timer")
    assert node.exists("pulse")
    assert node.exists("when.in")
    assert node.exists("when.out")
    assert not node.exists("wildcard.in")
    assert not node.exists("wildcard.out")


def test_when_pins_accept_a_match_and_refuse_gh(harness) -> None:
    """A WHEN sink takes a WHEN source and refuses a GH source (kind ``gh``)."""
    node = harness.drop("Pulse")
    other = harness.drop("Pulse")
    gh = harness.drop("GhAccessNode")
    src = pin_tag(node.tag_prefix, "when", "out")
    other_in = pin_tag(other.tag_prefix, "when", "in")
    gh_out = pin_tag(gh.tag_prefix, "gh", "out")
    node_in = pin_tag(node.tag_prefix, "when", "in")

    harness.board.on_link("graph_editor", (src, other_in))
    assert harness.board.cables.connected(other_in)
    assert "linked" in harness.board.cables.last_note

    before = len(harness.board.cables.links)
    harness.board.on_link("graph_editor", (gh_out, node_in))
    assert len(harness.board.cables.links) == before
    assert not harness.board.cables.connected(node_in)
    assert "blocked" in harness.board.cables.last_note


def test_pad_emits_on_when_and_calls_the_cabled_sink(harness) -> None:
    source = harness.drop("Pulse")
    sink = harness.drop("Pulse")
    _link_when(harness, source, sink)

    source.click("pulse")
    out = pin_tag(sink.tag_prefix, "when", "out")
    assert harness.board.cables.values.get(out) == 1.0


def test_public_pulse_emits_on_the_source(harness) -> None:
    from pulse_app import pulse as fire

    node = harness.drop("Pulse")
    fire(node.tag_prefix)
    out = pin_tag(node.tag_prefix, "when", "out")
    assert harness.board.cables.values.get(out) == 1.0


def test_timer_fires_pulse_after_the_interval(harness) -> None:
    node = harness.drop("Pulse")
    node.set("timer", 0.1)
    node.set("timer_on", True)
    out = pin_tag(node.tag_prefix, "when", "out")
    harness.board.cables.tick(0.12)
    assert harness.board.cables.values.get(out) == 1.0
