"""Pull Number reads the pull-request number off a JSON packet."""

from __future__ import annotations

from pull_number_app import pull_number


def test_the_number_field_is_the_face() -> None:
    packet = {
        "event": "pull_request",
        "delivery": "d1",
        "body": {
            "action": "opened",
            "number": 358,
            "pull_request": {"number": 358, "title": "ship"},
        },
    }
    assert pull_number(packet) == "358"


def test_the_nested_number_is_used_when_the_top_field_is_missing() -> None:
    packet = {
        "event": "pull_request",
        "delivery": "d1",
        "body": {"pull_request": {"number": 12}},
    }
    assert pull_number(packet) == "12"


def test_a_packet_without_a_number_is_blank() -> None:
    packet = {"event": "pull_request", "delivery": "d1", "body": {"action": "opened"}}
    assert pull_number(packet) == ""
    assert pull_number(None) == ""
