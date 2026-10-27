"""Git Webhook reads signed pull-request packets and paints the latest one."""

from __future__ import annotations

import json

from git_webhook_app import (
    face_fields,
    lamp_color,
    load_packets,
    read_deliveries,
)
from samdesk_contracts.chrome import MUTED, STATUS_OK, STATUS_PENDING
from samdesk_contracts.paths import pull_requests_path


def _packet(action: str, number: int, title: str, merged: bool, delivery: str) -> dict:
    return {
        "event": "pull_request",
        "delivery": delivery,
        "body": {
            "action": action,
            "number": number,
            "pull_request": {
                "title": title,
                "merged": merged,
                "merge_commit_sha": "abc123",
            },
            "repository": {"full_name": "SamJBoyer/SamDesk"},
            "sender": {"login": "sam"},
        },
    }


def test_a_closed_pull_with_a_sha_is_not_merged() -> None:
    packet = _packet("closed", 343, "Leave it closed", False, "d1")
    assert face_fields(packet) == {
        "action": "closed",
        "number": "#343",
        "title": "Leave it closed",
        "merged": "no",
    }
    assert lamp_color(packet) == MUTED


def test_a_merge_is_closed_and_merged() -> None:
    packet = _packet("closed", 12, "Show the webhook", True, "d2")
    assert face_fields(packet)["merged"] == "yes"
    assert lamp_color(packet) == STATUS_OK
    assert lamp_color(None) == STATUS_PENDING
    assert face_fields(None)["action"] == "waiting"


def test_packets_come_back_newest_first(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SAMDESK_LOGS_ROOT", str(tmp_path))
    path = pull_requests_path()
    path.parent.mkdir(parents=True)
    older = _packet("opened", 12, "Show the webhook", False, "older")
    newer = _packet("synchronize", 12, "Show the webhook", False, "newer")
    path.write_text(
        "not json\n"
        + json.dumps({"event": "ping", "delivery": "p", "body": {}})
        + "\n"
        + json.dumps(older)
        + "\n"
        + json.dumps(newer)
        + "\n",
        encoding="utf-8",
    )
    found = load_packets(path)
    assert [item["delivery"] for item in found] == ["newer", "older"]
    assert found[0]["body"]["pull_request"]["merge_commit_sha"] == "abc123"

    from git_webhook_app import GitWebhookNode, _LIVE

    node = GitWebhookNode()
    node._root_tag = "wh"
    _LIVE["wh"] = node
    try:
        deliveries = read_deliveries("wh")
    finally:
        _LIVE.pop("wh", None)
    assert [item["delivery"] for item in deliveries] == ["newer", "older"]
    assert read_deliveries("missing") == []
    assert face_fields(deliveries[0])["action"] == "synchronize"
