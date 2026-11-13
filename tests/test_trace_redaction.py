"""Trace records and AGENTLOG lines never carry a secret value.

``json.dumps`` escapes a quote, backslash, or newline, so redacting the dumped
text misses a secret that holds one. Values are redacted before they are
serialized, and the short session lines are redacted too.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from samdesk_contracts import secrets as secrets_module
from samdesk_contracts.secrets import redact_json
from samdesk_contracts.trace import LOG_STREAM, TRACE_STREAM, TraceFile

# Every one of these changes spelling when JSON-escaped.
AWKWARD = {
    "newline": "line-one-of-a-key\nline-two-of-a-key",
    "quote": 'has"a"quote-in-it-1234',
    "backslash": "C:\\keys\\prod\\secret-9876",
    "tab": "tab\tseparated\tsecret-55",
    "plain": "plain-secret-value-0001",
}


class _Stream:
    def __init__(self) -> None:
        self.entries: list[tuple[str, dict[str, str]]] = []

    def xadd(self, stream: str, fields: dict[str, str], **_: Any) -> str:
        self.entries.append((stream, dict(fields)))
        return "1-0"

    def hset(self, *args: Any, **kwargs: Any) -> int:
        return 1

    def expire(self, *args: Any, **kwargs: Any) -> bool:
        return True

    def hgetall(self, key: str) -> dict[str, str]:
        return {}


@pytest.fixture
def trace(tmp_path, monkeypatch):
    for name in ("GH_TOKEN", "CURSOR_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("SAMDESK_SECRETS_DIR", raising=False)
    client = _Stream()
    handle = TraceFile(tmp_path / "t.jsonl", "bc-1", graph="g", issue="7", client=client)
    return handle, client


def _records(client: _Stream, stream: str) -> list[dict[str, str]]:
    return [fields for name, fields in client.entries if name == stream]


@pytest.mark.parametrize("kind", sorted(AWKWARD))
def test_a_secret_with_json_special_characters_is_redacted_in_a_record(
    trace, monkeypatch, kind
) -> None:
    handle, client = trace
    secret = AWKWARD[kind]
    monkeypatch.setenv("GH_TOKEN", secret)

    handle.write(
        "tool_call",
        name="shell",
        args={"command": f"curl -H 'Authorization: {secret}' x", "nested": [secret, {"k": secret}]},
        result=f"echo {secret}",
    )

    (entry,) = _records(client, TRACE_STREAM)
    line = entry["record"]
    # Neither the raw value nor its JSON-escaped spelling survives.
    assert secret not in line
    assert json.dumps(secret)[1:-1] not in line
    record = json.loads(line)
    assert secret not in json.dumps(record, ensure_ascii=False)
    assert "[redacted:GH_TOKEN]" in record["args"]["command"]
    assert record["args"]["nested"][0] == "[redacted:GH_TOKEN]"
    assert record["args"]["nested"][1] == {"k": "[redacted:GH_TOKEN]"}
    assert record["name"] == "shell"


def test_a_secret_is_redacted_in_the_file_fallback_too(trace, monkeypatch) -> None:
    handle, _client = trace
    secret = AWKWARD["newline"]
    monkeypatch.setenv("GH_TOKEN", secret)
    handle._client = None
    handle._retry_at = float("inf")  # Redis is "down": the record is appended to the file

    handle.write("assistant", text=f"the key is {secret}")

    text = handle.path.read_text(encoding="utf-8")
    assert secret not in text
    assert json.dumps(secret)[1:-1] not in text
    assert "[redacted:GH_TOKEN]" in text


@pytest.mark.parametrize("kind", sorted(AWKWARD))
def test_agentlog_lines_are_redacted(trace, monkeypatch, kind) -> None:
    handle, client = trace
    secret = AWKWARD[kind]
    monkeypatch.setenv("GH_TOKEN", secret)

    handle.log(f"launching with {secret} now", level="INFO")

    (entry,) = _records(client, LOG_STREAM)
    assert secret not in entry["line"]
    assert entry["line"] == "launching with [redacted:GH_TOKEN] now"
    assert "\n" not in entry["line"]


def test_agentlog_still_collapses_whitespace_and_skips_blank_lines(trace) -> None:
    handle, client = trace
    handle.log("  a \n b\t c  ")
    handle.log("   \n ")
    assert [e["line"] for e in _records(client, LOG_STREAM)] == ["a b c"]


def test_every_declared_secret_name_is_redacted_not_only_the_platform_ones(
    trace, monkeypatch
) -> None:
    handle, client = trace
    monkeypatch.setattr(secrets_module, "_redaction_names", lambda: ("NOTION_KEY",))
    monkeypatch.setenv("NOTION_KEY", 'ntn"secret\\value')

    handle.write("assistant", text='use ntn"secret\\value please')
    (entry,) = _records(client, TRACE_STREAM)
    assert "ntn" not in json.loads(entry["record"])["text"].replace("[redacted:NOTION_KEY]", "")


def test_redact_json_walks_keys_values_and_sequences() -> None:
    values = {"GH_TOKEN": "tok\nen-value-123"}
    data = {
        "tok\nen-value-123": ["a tok\nen-value-123 b", ("tuple", "tok\nen-value-123")],
        "n": 5,
        "flag": True,
        "none": None,
    }
    out = redact_json(data, values)
    assert out == {
        "[redacted:GH_TOKEN]": ["a [redacted:GH_TOKEN] b", ["tuple", "[redacted:GH_TOKEN]"]],
        "n": 5,
        "flag": True,
        "none": None,
    }
    assert redact_json(data, {}) is data  # nothing to hide: untouched


def test_a_short_value_is_left_alone(trace, monkeypatch) -> None:
    handle, client = trace
    monkeypatch.setenv("GH_TOKEN", "short")  # under the 8-character floor
    handle.write("assistant", text="this is a short note")
    (entry,) = _records(client, TRACE_STREAM)
    assert json.loads(entry["record"])["text"] == "this is a short note"
