"""Pulse node view: WHEN timer/tap. Incoming WHEN calls PULSE.

The model's pulse, timer and parameter logic is headless in
``test_simple_source_models``. These canvas tests keep the view: its widgets,
its pins, and that the pad, the public call and the timer fields reach the
runner.
"""

from __future__ import annotations

import pytest
from samdesk_ui.cables import pin_tag

pytestmark = pytest.mark.canvas


def _link_when(harness, output, input) -> None:
    src = pin_tag(output.tag_prefix, "when", "out")
    dst = pin_tag(input.tag_prefix, "when", "in")
    harness.board.on_link("graph_editor", (src, dst))
    harness.settle()


def _pulses(harness, node) -> int:
    return int(harness.live_model(node).state()["pulses"])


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
    """A WHEN input takes a WHEN output and refuses a REPO output."""
    node = harness.drop("Pulse")
    other = harness.drop("Pulse")
    gh = harness.drop("GhAccessNode")
    src = pin_tag(node.tag_prefix, "when", "out")
    other_in = pin_tag(other.tag_prefix, "when", "in")
    gh_out = pin_tag(gh.tag_prefix, "repo", "out")
    node_in = pin_tag(node.tag_prefix, "when", "in")

    harness.board.on_link("graph_editor", (src, other_in))
    harness.settle()
    assert harness.board.cables.connected(other_in)
    assert "linked" in harness.board.cables.last_note

    before = len(harness.board.cables.links)
    harness.board.on_link("graph_editor", (gh_out, node_in))
    harness.settle()
    assert len(harness.board.cables.links) == before
    assert not harness.board.cables.connected(node_in)
    assert "blocked" in harness.board.cables.last_note


def test_pad_emits_on_when_and_calls_the_cabled_input(harness) -> None:
    output = harness.drop("Pulse")
    input = harness.drop("Pulse")
    _link_when(harness, output, input)

    output.click("pulse")
    harness.settle()
    assert _pulses(harness, output) == 1
    # The cabled input's PULSE ran in the runner, off the output's WHEN.
    assert _pulses(harness, input) == 1


def test_public_pulse_emits_on_the_output(harness) -> None:
    from pulse_app import pulse as fire

    node = harness.drop("Pulse")
    fire(node.tag_prefix)
    harness.settle()
    assert _pulses(harness, node) == 1


def test_timer_fields_reach_the_runner_and_fire_pulse(harness) -> None:
    node = harness.drop("Pulse")
    node.set("timer", 0.1)
    node.set("timer_on", True)
    harness.pump(1)  # the view forwards the fields as set_timer
    harness.settle()
    state = harness.live_model(node).state()
    assert state["timer_on"] is True and state["seconds"] == pytest.approx(0.1)
    harness.wait_until(lambda: _pulses(harness, node) >= 1, message="the timer to fire PULSE")
