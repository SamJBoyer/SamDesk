"""FieldInbox.drain keeps the good messages when one publish is malformed."""

from __future__ import annotations

import logging

from samdesk_contracts.wire.signal import FieldInbox, encode_fields


class _PubSub:
    def __init__(self, messages: list[dict | None]) -> None:
        self._messages = list(messages)
        self.closed = False

    def subscribe(self, channel: str) -> None:
        self._messages.insert(0, {"type": "subscribe", "data": 1})

    def get_message(self, timeout: float = 0.0):
        return self._messages.pop(0) if self._messages else None

    def close(self) -> None:
        self.closed = True


class _Redis:
    def __init__(self, messages: list[dict | None]) -> None:
        self._pubsub = _PubSub(messages)

    def pubsub(self) -> _PubSub:
        return self._pubsub


def _message(data) -> dict:
    return {"type": "message", "channel": "WORK:x", "data": data}


def test_a_malformed_message_does_not_lose_the_batch(caplog) -> None:
    good_a = encode_fields({"order_id": "a", "instructions": "first"})
    good_b = encode_fields({"order_id": "b"})
    inbox = FieldInbox(
        _Redis(
            [
                _message(good_a),
                _message("{not json"),
                _message(b"\xff\xfe"),  # not UTF-8
                _message("[1, 2]"),  # JSON, but not a map
                _message(12),  # not a string
                {"type": "pmessage", "data": "ignored"},
                _message(good_b),
            ]
        ),
        "WORK:x",
    )

    with caplog.at_level(logging.WARNING, logger="samdesk_contracts.wire.signal"):
        drained = inbox.drain()

    assert [m["order_id"] for m in drained] == ["a", "b"]
    assert drained[0]["instructions"] == "first"
    warnings = [r.getMessage() for r in caplog.records]
    assert len(warnings) == 4
    assert all("WORK:x" in w for w in warnings)


def test_the_log_names_the_failure_but_not_the_payload(caplog) -> None:
    secret_text = "do-not-log-this-ticket-body"
    inbox = FieldInbox(_Redis([_message('{"instructions": "' + secret_text)]), "WORK:x")

    with caplog.at_level(logging.WARNING, logger="samdesk_contracts.wire.signal"):
        assert inbox.drain() == []

    assert caplog.records
    assert secret_text not in caplog.text
    assert "JSONDecodeError" in caplog.text


def test_a_clean_batch_and_an_empty_channel_are_unchanged() -> None:
    assert FieldInbox(_Redis([]), "WORK:x").drain() == []
    inbox = FieldInbox(_Redis([_message(encode_fields({"k": None, "n": 3}))]), "WORK:x")
    assert inbox.drain() == [{"k": "", "n": "3"}]
