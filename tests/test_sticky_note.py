"""Sticky Note: the text stays on the square, and the type shrinks to fit.

Headless checks cover the fitter, the model, and the catalog entry. The canvas
check hosts the node and asserts a long note uses a smaller font whose wrapped
block still fits the field.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from samdesk_contracts import discover_frontends
from samdesk_contracts.chrome import STICKY, costume_for
from samdesk_contracts.runner.model import check_model_class
from samdesk_runtime import ModelHost, Scheduler
from sticky_note_app import _LIVE, read_parameters
from sticky_note_fit import choose_font_size
from sticky_note_model import StickyNoteModel

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "source"


def _never(text: str, size: int, wrap_width: float) -> tuple[float, float]:
    raise AssertionError("empty text is not measured")


def test_empty_text_keeps_the_base_size() -> None:
    assert choose_font_size("", 100, 40, 16, _never) == 16


def test_text_that_fits_stays_at_the_base_size() -> None:
    def measure(text: str, size: int, wrap_width: float) -> tuple[float, float]:
        _ = text, size
        return 10.0, 10.0

    assert choose_font_size("hi", 100, 40, 16, measure) == 16


def test_text_steps_down_until_it_fits() -> None:
    def measure(text: str, size: int, wrap_width: float) -> tuple[float, float]:
        _ = text
        if size <= 9:
            return wrap_width, 20.0
        return wrap_width + 1.0, 80.0

    assert choose_font_size("lots", 100, 40, 16, measure) == 9


def test_when_nothing_fits_the_size_is_one() -> None:
    def measure(text: str, size: int, wrap_width: float) -> tuple[float, float]:
        _ = text, size, wrap_width
        return 9999.0, 9999.0

    assert choose_font_size("lots", 10, 10, 16, measure) == 1


def test_a_longer_note_never_picks_a_larger_size() -> None:
    def measure(text: str, size: int, wrap_width: float) -> tuple[float, float]:
        _ = wrap_width
        return len(text) * size * 0.5, float(size)

    short = choose_font_size("hi", 80, 40, 16, measure)
    longer = choose_font_size("hi " * 40, 80, 40, 16, measure)
    assert short == 16
    assert longer < short


def test_the_model_fits_the_contract_and_keeps_the_note() -> None:
    assert check_model_class(StickyNoteModel) == []
    scheduler = Scheduler(name="sticky")
    host = ModelHost("notes", scheduler)
    try:
        member = host.add_member(
            "n", "StickyNote", StickyNoteModel, parameters={"NOTE": "hi"}
        )
        model = member.model
        assert model is not None
        assert model.state() == {"text": "hi"}
        assert model.parameters()["NOTE"] == "hi"
        model.set_parameters({"NOTE": "there"})
        assert model.state()["text"] == "there"
        assert model.parameters()["NOTE"] == "there"
        model.restore({"text": "kept"})
        assert model.state()["text"] == "kept"
        assert model.parameters()["NOTE"] == "kept"
    finally:
        scheduler.close()


def test_the_catalog_entry_is_a_note_with_no_cables() -> None:
    spec = discover_frontends()["StickyNote"]
    assert spec.native_graph is True
    assert spec.backends == ()
    assert spec.parameters == ("NOTE",)
    assert spec.actions == ()
    assert spec.pins == ()
    assert spec.summary.endswith(".") and "\n" not in spec.summary
    assert spec.read_parameters is not None
    assert costume_for("StickyNote").title.strip() == "STICKY NOTE"


def test_the_model_spec_imports_no_dear_pygui() -> None:
    code = (
        "import sys\n"
        "from samdesk_contracts.discovery import load_model_spec\n"
        "from samdesk_contracts.runner.model import check_model_class\n"
        "spec = load_model_spec('StickyNote')\n"
        "assert spec is not None and spec.name == 'StickyNote'\n"
        "assert check_model_class(spec.model) == []\n"
        "leaked = sorted(m for m in sys.modules if m.split('.')[0] in "
        "{'dearpygui', 'samdesk_ui', 'samdesk_canvas', 'samdesk_engine'} or m.endswith('_app'))\n"
        "print(','.join(leaked))\n"
    )
    env = {
        "PYTHONPATH": str(SOURCE / "contracts"),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "SAMDESK_LOGS_ROOT": os.environ.get("SAMDESK_LOGS_ROOT", ""),
    }
    out = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""


def _near_paper(red: int, green: int, blue: int) -> bool:
    return abs(red - STICKY[0]) < 28 and abs(green - STICKY[1]) < 36 and 60 < blue < 190


@pytest.mark.canvas
def test_the_face_is_yellow_and_type_shrinks_to_fit() -> None:
    import dearpygui.dearpygui as dpg

    import node_harness as nh
    from samdesk_ui import capture

    with nh.NodeStage() as stage:
        stage.host("StickyNote", "one")
        prefix = stage.member.hosted_tag()
        node = _LIVE[prefix]
        note = f"{prefix}::note"
        assert dpg.get_value(note) == "label the gate"
        assert node._wrap_on
        assert node._font_px == 16

        grabbed: dict = {}
        capture.request_frame(lambda frame: grabbed.setdefault("frame", frame))
        stage.pump(12)
        frame = grabbed["frame"]
        width, height, rgb = frame.rgb()
        x0, y0 = (int(v) for v in dpg.get_item_rect_min(note))
        x1, y1 = (int(v) for v in dpg.get_item_rect_max(note))
        paper = 0
        seen = 0
        for y in range(max(0, y0), min(height, y1), 4):
            for x in range(max(0, x0), min(width, x1), 4):
                index = (y * width + x) * 3
                seen += 1
                if _near_paper(rgb[index], rgb[index + 1], rgb[index + 2]):
                    paper += 1
        assert seen > 20
        assert paper / seen > 0.5

        huge = "word " * 2000
        dpg.set_value(note, huge)
        stage.pump(8)
        assert node._font_px < 16
        assert dpg.does_item_exist(f"font_node_{node._font_px}")
        inner_w, inner_h = node.content_box()
        block_w, block_h = dpg.get_text_size(
            huge, wrap_width=inner_w, font=f"font_node_{node._font_px}"
        )
        assert block_w <= inner_w + 1
        assert block_h <= inner_h + 1
        assert read_parameters(prefix)["NOTE"] == huge
