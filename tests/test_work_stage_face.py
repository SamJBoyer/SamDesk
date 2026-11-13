"""Work stage rows are labels: when, model, ticket. Not buttons."""

from __future__ import annotations

from pathlib import Path

import dearpygui.dearpygui as dpg
import pytest
from PIL import Image

import node_harness as nh
from samdesk_contracts import layout
from work_stage_app import FACE_ROWS, _LIVE

pytestmark = pytest.mark.canvas


@pytest.fixture
def stage():
    with nh.NodeStage() as booted:
        yield booted


def _tip(tag: str) -> str:
    return str(dpg.get_value(f"{tag}::tip_text"))


def _label(tag: str) -> str:
    return str(dpg.get_item_configuration(tag).get("label") or "")


def test_rows_are_labels_with_tooltips(stage: nh.NodeStage, monkeypatch) -> None:
    # No listener: with the test Redis fenced off it would report itself down
    # on the ticket row, which is the next test.
    monkeypatch.setattr("work_stage_app.WorkStage._start", lambda self: None)
    stage.host("WorkStage")
    prefix = stage.member.hosted_tag()
    for suffix, label, tip in FACE_ROWS:
        tag = f"{prefix}::{suffix}"
        assert _label(tag) == label
        assert dpg.get_item_callback(tag) is None
        assert _tip(tag) == tip
    assert {label for _suffix, label, _tip in FACE_ROWS} == {"when", "model", "ticket"}


def test_a_failing_stage_shows_the_reason_on_the_ticket_row(
    stage: nh.NodeStage, monkeypatch
) -> None:
    from work_stage_app import TICKET_TIP

    monkeypatch.setattr("work_stage_app.WorkStage._start", lambda self: None)
    stage.host("WorkStage")
    prefix = stage.member.hosted_tag()
    node = _LIVE[prefix]
    node.evaluate(0.0)
    assert _tip(f"{prefix}::ticket") == TICKET_TIP

    node._fault = "no WHERE sink — order o-1 not forwarded"
    node.evaluate(0.0)
    assert _tip(f"{prefix}::ticket") == node._fault

    node._fault = ""
    node.evaluate(0.0)
    assert _tip(f"{prefix}::ticket") == TICKET_TIP


def test_rows_show_every_letter_and_stay_narrow(stage: nh.NodeStage) -> None:
    stage.host("WorkStage")
    prefix = stage.member.hosted_tag()
    font = layout.first_existing_font("font_node_16", "font_body")
    for suffix, label, _tip in FACE_ROWS:
        tag = f"{prefix}::{suffix}"
        assert _label(tag) == label
        assert len(label) > 1
        width = float(dpg.get_item_state(tag)["rect_size"][0])
        text = dpg.get_text_size(label, font=font) if font else dpg.get_text_size(label)
        assert text is not None and width + 1 >= float(text[0])
        assert width < layout.W_XS


def test_model_tooltip_is_the_cabled_model(stage: nh.NodeStage, monkeypatch) -> None:
    stage.host("WorkStage")
    prefix = stage.member.hosted_tag()
    node = _LIVE[prefix]
    monkeypatch.setattr(
        "work_stage_app.connected_model",
        lambda _tag: "composer-2.5 fast",
    )
    node.evaluate(0.0)
    assert _label(f"{prefix}::model") == "model"
    assert _tip(f"{prefix}::model") == "composer-2.5 fast"


def test_rows_do_not_paint_a_button_face(stage: nh.NodeStage, tmp_path: Path) -> None:
    """The row's empty side is the node body, not a button fill or a hover plate."""
    stage.host("WorkStage")
    prefix = stage.member.hosted_tag()
    path = tmp_path / "stage.png"
    stage.screenshot(path, crop=False)
    image = Image.open(path).convert("RGB")
    for suffix, _label, _tip in FACE_ROWS:
        state = dpg.get_item_state(f"{prefix}::{suffix}")
        origin = state["rect_min"]
        size = state["rect_size"]
        pixel = image.getpixel((int(origin[0] + 8), int(origin[1] + size[1] / 2)))
        assert pixel[0] < 24 and pixel[1] < 28 and pixel[2] < 40, (suffix, pixel)


def test_when_flashes_without_a_button_face(stage: nh.NodeStage) -> None:
    stage.host("WorkStage")
    prefix = stage.member.hosted_tag()
    tag = f"{prefix}::when"
    node = _LIVE[prefix]
    node.stamp()
    assert dpg.get_item_theme(tag) == node._hot_theme
    node.evaluate(1.0)
    assert dpg.get_item_theme(tag) == node._idle_theme
    assert dpg.get_item_callback(tag) is None
