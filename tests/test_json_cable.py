"""JSON cable: the whole packet arrives, and the input picks the field."""

from __future__ import annotations

import json
from pathlib import Path

from samdesk_ui.cables import (
    bind_graph,
    connected_json,
    deliver_json,
    pin_tag,
)
from samdesk_contracts.json_cable import (
    DeliveryWatch,
    face,
    face_line,
    json_at,
    packet_from_line,
    read_appended,
    store_pull_request,
)

ROOT = Path(__file__).resolve().parents[1]


def _packet(delivery: str, action: str, number: int, title: str) -> dict:
    return {
        "event": "pull_request",
        "delivery": delivery,
        "body": {
            "action": action,
            "number": number,
            "pull_request": {"number": number, "title": title, "merged": False},
        },
    }


def _link(src: str, dst: str, item: str):
    from samdesk_canvas.board.cables import Link

    return Link(
        item=item,
        src=src,
        dst=dst,
        kind="json",
        theme=0,
        color_item="absent",
        hover_item="absent",
    )


def test_a_pull_request_is_stored_whole(tmp_path: Path) -> None:
    path = tmp_path / "pull-requests.jsonl"
    body = {"action": "opened", "number": 9, "pull_request": {"title": "Whole", "body": "Closes #3"}}
    assert store_pull_request("ping", "d", body, path) is False
    assert store_pull_request("pull_request", "", body, path) is False
    assert store_pull_request("pull_request", "d1", json.dumps(body).encode(), path)
    assert not path.read_text(encoding="utf-8").startswith("ping")
    stored = packet_from_line(path.read_text(encoding="utf-8"))
    assert stored is not None
    assert stored["body"]["pull_request"]["body"] == "Closes #3"
    assert json_at(stored, "body.pull_request.merged") is None
    assert face(stored) == {"action": "opened", "number": "9", "title": "Whole"}
    assert "d1" not in face_line(face(stored))


def test_a_partial_line_waits_for_the_newline(tmp_path: Path) -> None:
    path = tmp_path / "pull-requests.jsonl"
    path.write_text('{"event": "pull_request", "delivery": "d1", "body": {"action": "opened"}}', encoding="utf-8")
    offset, packets = read_appended(path, 0)
    assert offset == 0
    assert packets == []
    path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    offset, packets = read_appended(path, 0)
    assert offset > 0
    assert packets[0]["delivery"] == "d1"


def test_opening_onto_a_log_does_not_replay_it(tmp_path: Path) -> None:
    path = tmp_path / "pull-requests.jsonl"
    store_pull_request("pull_request", "old", {"action": "opened", "number": 1}, path)
    watch = DeliveryWatch()
    assert watch.take(path) == []
    assert watch.latest is not None
    assert watch.latest["delivery"] == "old"
    store_pull_request("pull_request", "new", {"action": "closed", "number": 1}, path)
    fresh = watch.take(path)
    assert [item["delivery"] for item in fresh] == ["new"]
    assert json_at(fresh[0], "body.action") == "closed"


def test_deliver_holds_the_flat_fields_and_a_packet_path() -> None:
    from samdesk_canvas.board.cables import CableGraph

    bus = CableGraph()
    src = pin_tag("output", "json", "out")
    first = pin_tag("one", "json", "in")
    bus.outgoing[src] = ["a"]
    bus.links["a"] = _link(src, first, "a")
    bus.incoming[first] = ["a"]
    bind_graph(bus)
    try:
        deliver_json("output", _packet("abc", "opened", 356, "JSON cable"))
        held = connected_json("one")
        assert held["delivery"] == "abc"
        assert held["action"] == "opened"
        assert held["number"] == "356"
        assert held["title"] == "JSON cable"
        assert held["merged"] == "false"
        assert held["packet_path"].endswith("abc.json")
        deliver_json("output", {"event": "pull_request", "body": {}})
        assert connected_json("one")["delivery"] == "abc"
    finally:
        bind_graph(None)


def test_a_nested_packet_is_refused_and_does_not_replace_the_value() -> None:
    from samdesk_canvas.board.cables import CableGraph

    bus = CableGraph()
    src = pin_tag("output", "json", "out")
    deliver_json("output", _packet("outer", "opened", 1, "yes"))
    # CableGraph.write is what deliver_json uses once a graph is bound.
    bind_graph(bus)
    try:
        deliver_json("output", _packet("outer", "opened", 1, "yes"))
        assert bus.values[src]["delivery"] == "outer"
        assert bus.values[src]["title"] == "yes"
        bus.write(src, _packet("inner", "edited", 1, "nope"))
        assert bus.values[src]["delivery"] == "outer"
        assert "body" not in bus.values[src]
    finally:
        bind_graph(None)


def test_recorded_sample_faces_as_an_opened_pull() -> None:
    path = ROOT / "tests" / "fixtures" / "json_cable" / "pull-requests.jsonl"
    first = path.read_text(encoding="utf-8").splitlines()[0]
    pkt = packet_from_line(first)
    assert pkt is not None
    shown = face(pkt)
    assert shown["action"] == "opened"
    assert shown["number"] == "356"
    assert "JSON cable" in shown["title"]
    assert pkt["delivery"] not in shown["title"]
    assert json_at(pkt, "body.pull_request.merged") is False
