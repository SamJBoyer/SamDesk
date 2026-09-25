"""Aether demo nodes + typed cables on the real canvas."""

from __future__ import annotations

import dearpygui.dearpygui as dpg
import pytest
from megadesk_contracts.cables import pin_tag

pytestmark = pytest.mark.canvas


def test_catalog_offers_the_aether_demo_nodes(harness) -> None:
    from engine.megadesk_registry import all_fe_specs

    names = {spec.name for spec in all_fe_specs()}
    assert {"oscillator", "chroma", "stage"} <= names
    specs = {spec.name: spec for spec in all_fe_specs()}
    assert specs["oscillator"].native_graph is True
    assert specs["chroma"].backends == ()


def test_demo_pins_exist_on_the_hosted_node(harness) -> None:
    pulse = harness.drop("oscillator")
    chroma = harness.drop("chroma")
    assert pulse.exists("signal.out")
    assert pulse.exists("gate.out")
    assert pulse.exists("wave")
    assert chroma.exists("signal.in")
    assert chroma.exists("flash.in")
    assert chroma.exists("color.out")


def test_typed_cables_accept_a_match_and_refuse_a_mismatch(harness) -> None:
    pulse = harness.drop("oscillator")
    chroma = harness.drop("chroma")
    src = pin_tag(pulse.tag_prefix, "signal", "out")
    dst = pin_tag(chroma.tag_prefix, "signal", "in")
    flash = pin_tag(chroma.tag_prefix, "flash", "in")

    harness.engine.on_link("graph_editor", (src, dst))
    assert harness.engine.cables.connected(dst)
    assert len(harness.engine.cables.links) == 1
    assert "linked" in harness.engine.cables.last_note

    before = len(harness.engine.cables.links)
    harness.engine.on_link("graph_editor", (src, flash))
    assert len(harness.engine.cables.links) == before
    assert not harness.engine.cables.connected(flash)
    assert "blocked" in harness.engine.cables.last_note


def test_rewire_demo_patch_moves_signal_into_chroma(harness) -> None:
    pulse = harness.drop("oscillator")
    chroma = harness.drop("chroma")
    stage = harness.drop("stage")
    harness.engine.rewire_demo()
    harness.pump(12)

    chroma_in = pin_tag(chroma.tag_prefix, "signal", "in")
    stage_sig = pin_tag(stage.tag_prefix, "signal", "in")
    assert harness.engine.cables.connected(chroma_in)
    assert harness.engine.cables.connected(stage_sig)
    assert len(harness.engine.cables.links) == 5

    pulse_out = pin_tag(pulse.tag_prefix, "signal", "out")
    signal = harness.engine.cables.values.get(pulse_out)
    assert isinstance(signal, float)
    envelope = harness.engine.cables.values.get(
        pin_tag(chroma.tag_prefix, "envelope", "out")
    )
    assert isinstance(envelope, float)
    color = harness.engine.cables.values.get(pin_tag(chroma.tag_prefix, "color", "out"))
    assert isinstance(color, tuple) and len(color) >= 3
    assert stage.exists("readout")
    assert dpg.get_value(stage.tag("readout")).startswith("in")


def test_work_pins_cable_a_gate_to_a_factory(harness) -> None:
    dispatcher = harness.drop("work_dispatcher")
    factory = harness.drop("cloud_factory")
    src = pin_tag(dispatcher.tag_prefix, "work", "out")
    dst = pin_tag(factory.tag_prefix, "work", "in")
    assert dispatcher.exists("work.out")
    assert factory.exists("work.in")
    harness.engine.on_link("graph_editor", (src, dst))
    assert harness.engine.cables.connected(dst)
    sinks = harness.engine.cables.work_sinks(src)
    assert sinks == [{"sink_id": factory.member_id, "graphtype": "cloud_factory"}]


def test_work_sink_keeps_every_source(harness) -> None:
    first = harness.drop("work_dispatcher")
    second = harness.drop("work_dispatcher")
    factory = harness.drop("cloud_factory")
    dst = pin_tag(factory.tag_prefix, "work", "in")
    src_a = pin_tag(first.tag_prefix, "work", "out")
    src_b = pin_tag(second.tag_prefix, "work", "out")

    harness.engine.on_link("graph_editor", (src_a, dst))
    harness.engine.on_link("graph_editor", (src_b, dst))

    assert len(harness.engine.cables.links) == 2
    assert harness.engine.cables.connected(dst)
    expected = [{"sink_id": factory.member_id, "graphtype": "cloud_factory"}]
    assert harness.engine.cables.work_sinks(src_a) == expected
    assert harness.engine.cables.work_sinks(src_b) == expected
    assert {row["src"]["member_id"] for row in harness.engine.model.connections} == {
        first.member_id,
        second.member_id,
    }

    harness.engine.on_link("graph_editor", (src_a, dst))
    assert len(harness.engine.cables.links) == 2
    assert harness.engine.cables.last_note.startswith("already linked")

    link_b = next(
        link.item
        for link in harness.engine.cables.links.values()
        if link.src == src_b
    )
    harness.engine.on_delink("graph_editor", link_b)
    assert harness.engine.cables.connected(dst)
    assert len(harness.engine.cables.links) == 1
    assert harness.engine.cables.work_sinks(src_a) == expected
    assert harness.engine.cables.work_sinks(src_b) == []


def test_a_vanished_work_cable_can_be_drawn_again(harness) -> None:
    """A dead link widget must stop routing, and a later drag must seat it."""
    first = harness.drop("work_dispatcher")
    second = harness.drop("work_dispatcher")
    factory = harness.drop("cloud_factory")
    dst = pin_tag(factory.tag_prefix, "work", "in")
    src_a = pin_tag(first.tag_prefix, "work", "out")
    src_b = pin_tag(second.tag_prefix, "work", "out")
    harness.engine.on_link("graph_editor", (src_a, dst))
    harness.engine.on_link("graph_editor", (src_b, dst))
    link_b = next(
        link
        for link in harness.engine.cables.links.values()
        if link.src == src_b
    )
    dpg.delete_item(link_b.item)

    expected = [{"sink_id": factory.member_id, "graphtype": "cloud_factory"}]
    assert harness.engine.cables.work_sinks(src_b) == []
    assert harness.engine.cables.work_sinks(src_a) == expected
    assert len(harness.engine.cables.links) == 1
    assert not dpg.does_item_exist(link_b.theme)

    harness.engine.on_link("graph_editor", (src_b, dst))
    assert len(harness.engine.cables.links) == 2
    assert harness.engine.cables.last_note.startswith("linked")
    assert harness.engine.cables.work_sinks(src_b) == expected
    assert harness.engine.cables.work_sinks(src_a) == expected
    assert all(dpg.does_item_exist(link.item) for link in harness.engine.cables.links.values())


def test_a_signal_sink_keeps_a_single_cable(harness) -> None:
    first = harness.drop("oscillator")
    second = harness.drop("oscillator")
    chroma = harness.drop("chroma")
    dst = pin_tag(chroma.tag_prefix, "signal", "in")
    src_a = pin_tag(first.tag_prefix, "signal", "out")
    src_b = pin_tag(second.tag_prefix, "signal", "out")

    harness.engine.on_link("graph_editor", (src_a, dst))
    harness.engine.on_link("graph_editor", (src_b, dst))

    assert len(harness.engine.cables.links) == 1
    assert harness.engine.cables.connected(dst)
    assert next(iter(harness.engine.cables.links.values())).src == src_b


def test_wheel_zoom_scales_a_hosted_node(harness) -> None:
    driver = harness.drop("work_dispatcher", position=(80.0, 80.0))
    tag = driver.tag_prefix
    before = list(dpg.get_item_pos(tag))
    combo = driver.require("label_combo")
    width_before = dpg.get_item_configuration(combo)["width"]

    harness.engine.zoom_by(1, origin=(800.0, 600.0))
    harness.pump(2)

    assert harness.engine.zoom > 1.0
    after = list(dpg.get_item_pos(tag))
    assert after != before
    width_after = dpg.get_item_configuration(combo)["width"]
    assert width_after > width_before
    assert "zoom" in harness.engine.cables.last_note


def test_wheel_zoom_stays_under_the_cursor(harness) -> None:
    driver = harness.drop("work_dispatcher", position=(80.0, 80.0))
    tag = driver.tag_prefix
    before = list(dpg.get_item_pos(tag))

    harness.engine.zoom_by(1, origin=before)
    harness.pump(2)

    after = list(dpg.get_item_pos(tag))
    assert after[0] == pytest.approx(before[0], abs=1)
    assert after[1] == pytest.approx(before[1], abs=1)
