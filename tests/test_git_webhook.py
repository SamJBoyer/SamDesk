"""Git Webhook shows a signed pull_request packet and publishes it on JSON."""

from __future__ import annotations

from samdesk_contracts.cables import bind_graph, pin_tag
from samdesk_contracts.ingress_mail import append_packet

from git_webhook_app import (
    GitWebhookNode,
    _LIVE,
    merged_flag,
    read_deliveries,
    status_text,
    title_text,
)


def _packet(delivery: str, *, action: str = "closed", number: int = 343, merged: bool = False) -> dict:
    return {
        "event": "pull_request",
        "delivery": delivery,
        "body": {
            "action": action,
            "number": number,
            "pull_request": {
                "title": f"title {delivery}",
                "merged": merged,
                "merge_commit_sha": "abc123",
                "repository_field": {"kept": True},
            },
            "repository": {"full_name": "SamJBoyer/SamDesk"},
            "sender": {"login": "octocat"},
        },
    }


def test_the_face_uses_merged_and_not_the_sha() -> None:
    closed = _packet("a", merged=False)
    assert status_text(closed) == "closed  #343"
    assert title_text(closed) == "title a"
    assert merged_flag(closed) is False
    assert merged_flag(_packet("b", merged=True)) is True
    assert status_text({"event": "pull_request", "body": {"action": "opened"}}) == "opened"
    assert "abc123" not in status_text(closed)
    assert "delivery" not in status_text(closed)


def test_the_first_read_is_history_and_a_later_packet_is_published() -> None:
    class _Bus:
        def __init__(self) -> None:
            self.sent: list[tuple[str, dict]] = []

        def emit_json(self, pin: str, payload: dict) -> None:
            self.sent.append((pin, payload))

    bus = _Bus()
    bind_graph(bus)  # type: ignore[arg-type]
    tag = "samdesk::wh"
    node = GitWebhookNode()
    node._root_tag = tag
    _LIVE[tag] = node
    try:
        older = _packet("older", action="opened", number=1)
        newer = _packet("newer", action="synchronize", number=2, merged=True)
        append_packet(older)
        append_packet(newer)
        node.poll()
        assert bus.sent == []
        assert [item["delivery"] for item in read_deliveries(tag)] == ["newer", "older"]
        assert read_deliveries(tag)[0]["body"]["pull_request"]["merge_commit_sha"] == "abc123"
        assert read_deliveries(tag)[0]["body"]["repository"]["full_name"] == "SamJBoyer/SamDesk"
        arrived = _packet("arrived", action="closed", number=343, merged=False)
        append_packet(arrived)
        node.poll()
        assert len(bus.sent) == 1
        pin, payload = bus.sent[0]
        assert pin == pin_tag(tag, "json", "out")
        assert payload["event"] == "pull_request"
        assert payload["delivery"] == "arrived"
        assert payload["body"]["action"] == "closed"
        assert payload["body"]["number"] == 343
        assert payload["body"]["pull_request"]["merged"] is False
        assert payload["body"]["pull_request"]["merge_commit_sha"] == "abc123"
        assert payload["body"]["sender"]["login"] == "octocat"
        assert [item["delivery"] for item in read_deliveries(tag)] == [
            "arrived",
            "newer",
            "older",
        ]
        node.poll()
        assert len(bus.sent) == 1
    finally:
        bind_graph(None)
        _LIVE.pop(tag, None)
