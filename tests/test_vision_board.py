"""Vision board: colored stickies, frames, and the NOTES / CONTAINERS parameters."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from vision_board import (
    COLORS,
    PARAM_CONTAINERS,
    PARAM_NOTES,
    Board,
    dump_board,
    load_board,
    next_color,
)

pytestmark_canvas = pytest.mark.canvas


def test_round_trip_keeps_text_color_and_frame() -> None:
    board = Board()
    frame = board.add_frame("launch")
    note = board.add_note("ship it", color="amber", frame=frame.id)
    again = load_board(dump_board(board))
    assert again.frame(frame.id) is not None
    assert again.frame(frame.id).name == "launch"
    assert again.note(note.id) is not None
    assert again.note(note.id).text == "ship it"
    assert again.note(note.id).color == "amber"
    assert again.note(note.id).frame == frame.id


def test_legacy_geometry_joins_the_covering_frame() -> None:
    raw = {
        PARAM_NOTES: json.dumps(
            [
                {"id": "inside", "x": 10, "y": 10, "text": "in"},
                {"id": "outside", "x": 400, "y": 400, "text": "out"},
            ]
        ),
        PARAM_CONTAINERS: json.dumps(
            [{"id": "box", "x": 0, "y": 0, "w": 200, "h": 200, "name": "now"}]
        ),
    }
    board = load_board(raw)
    assert board.note("inside").frame == "box"
    assert board.note("inside").color == "teal"
    assert board.note("outside").frame == ""
    assert board.frame("box").name == "now"

    stored = json.loads(dump_board(board)[PARAM_NOTES])
    assert stored[0]["frame"] == "box"
    assert "x" not in stored[0]


def test_explicit_frame_wins_over_old_geometry() -> None:
    raw = {
        PARAM_NOTES: json.dumps(
            [{"id": "a", "x": 10, "y": 10, "text": "loose", "frame": ""}]
        ),
        PARAM_CONTAINERS: json.dumps(
            [{"id": "box", "x": 0, "y": 0, "w": 200, "h": 200, "name": "now"}]
        ),
    }
    board = load_board(raw)
    assert board.note("a").frame == ""


def test_bad_parameter_payloads_load_as_an_empty_board() -> None:
    board = load_board({PARAM_NOTES: "nope", PARAM_CONTAINERS: "{}"})
    assert board.notes == []
    assert board.frames == []
    assert load_board(None).rows() == []


def test_cycle_walks_the_papers_and_remove_frame_keeps_stickies() -> None:
    board = Board()
    frame = board.add_frame("later")
    note = board.add_note("colors", frame=frame.id)
    seen = [note.color]
    for _ in range(len(COLORS)):
        seen.append(board.cycle(note.id))
    assert seen[0] == "teal"
    assert seen[1:] == [next_color(color) for color in seen[:-1]]
    assert board.cycle("missing") == ""
    assert board.remove_frame(frame.id) is True
    assert board.frame(frame.id) is None
    assert board.note(note.id).frame == ""
    assert board.note(note.id).text == "colors"
    assert board.rows() == [("note", note.id)]


def test_unknown_frame_on_add_stays_loose() -> None:
    board = Board()
    note = board.add_note("orphan", frame="nope")
    assert note.frame == ""
    assert board.rows() == [("note", note.id)]


def test_spec_is_a_native_frontend_without_a_backend() -> None:
    from vision_board_node import PARAMETERS, get_be_spec, get_fe_spec

    spec = get_fe_spec()
    assert spec is not None
    assert spec.name == "vision_board"
    assert spec.native_graph is True
    assert spec.backends == ()
    assert spec.parameters == ("NOTES", "CONTAINERS")
    assert PARAMETERS == ("NOTES", "CONTAINERS")
    assert get_be_spec() is None
    assert get_fe_spec({PARAM_NOTES: "[]", "OTHER": "x"}).parameters == PARAMETERS


def test_api_on_a_missing_host_is_a_no_op() -> None:
    from vision_board_app import add_frame, add_note, cycle_note, list_frames, list_notes

    assert add_note("missing") == ""
    assert add_frame("missing") == ""
    assert cycle_note("missing", "n") == ""
    assert list_notes("missing") == []
    assert list_frames("missing") == []


@pytestmark_canvas
def test_catalog_offers_vision_board(harness) -> None:
    from engine.megadesk_registry import all_fe_specs

    specs = {spec.name: spec for spec in all_fe_specs()}
    assert "vision_board" in specs
    assert specs["vision_board"].native_graph is True
    assert specs["vision_board"].backends == ()


@pytestmark_canvas
def test_buttons_add_color_and_cut_a_sticky(harness) -> None:
    import vision_board_app

    board = harness.drop("vision_board")
    assert board.exists("note_btn")
    assert board.exists("frame_btn")
    assert board.exists("hue_btn")
    assert board.exists("cut_btn")
    assert board.exists("board")
    assert board.get("empty") == "clear"
    assert vision_board_app.list_notes(board.tag_prefix) == []

    board.click("note_btn")
    notes = [
        s
        for s in board.suffixes()
        if s.startswith("note_text_") and s.count("::") == 0
    ]
    assert len(notes) == 1
    assert not board.exists("empty")
    board.type_into(notes[0], "ship it")
    board.click("hue_btn")

    stored = vision_board_app.list_notes(board.tag_prefix)
    assert stored[0]["text"] == "ship it"
    assert stored[0]["color"] == "magenta"

    board.click("frame_btn")
    frames = vision_board_app.list_frames(board.tag_prefix)
    assert len(frames) == 1
    frame_field = f"frame_text_{frames[0]['id']}"
    board.type_into(frame_field, "launch")
    board.click("note_btn")
    grouped = vision_board_app.list_notes(board.tag_prefix)
    assert any(item["frame"] == frames[0]["id"] for item in grouped)
    assert vision_board_app.list_frames(board.tag_prefix)[0]["name"] == "launch"

    pulsing = next(item for item in grouped if item["frame"] == frames[0]["id"])
    vision_board_app.remove_note(board.tag_prefix, pulsing["id"])
    assert all(item["id"] != pulsing["id"] for item in vision_board_app.list_notes(board.tag_prefix))
    vision_board_app.remove_frame(board.tag_prefix, frames[0]["id"])
    assert vision_board_app.list_frames(board.tag_prefix) == []
    assert vision_board_app.list_notes(board.tag_prefix)


@pytestmark_canvas
def test_graph_parameters_restore_the_board(harness, tmp_path: Path) -> None:
    import vision_board_app
    from vision_board import dump_board

    model = Board()
    frame = model.add_frame("launch")
    model.add_note("ship it", color="amber", frame=frame.id)
    path = tmp_path / "board.json"
    member_id = str(uuid.uuid4())
    path.write_text(
        json.dumps(
            {
                "members": {
                    member_id: {
                        "member_id": member_id,
                        "type": "megadesk",
                        "nickname": "vision_board",
                        "node_name": "vision_board",
                        "position": [40.0, 40.0],
                        "parameters": dump_board(model),
                        "data": {
                            "width": 340.0,
                            "height": 160.0,
                            "node_name": "vision_board",
                        },
                    }
                },
                "connections": [],
            }
        ),
        encoding="utf-8",
    )
    harness.load_graph(path)
    hosted = harness.driver_for("vision_board")
    assert hosted.get(f"note_text_{model.notes[0].id}") == "ship it"
    assert hosted.get(f"frame_text_{frame.id}") == "launch"
    notes = vision_board_app.list_notes(hosted.tag_prefix)
    assert notes[0]["color"] == "amber"
    assert notes[0]["frame"] == frame.id
