"""Secret values never reach a log line or a trace."""

from __future__ import annotations

import json
import logging

from samdesk_contracts.secrets import (
    ENV_SECRETS_DIR,
    RedactingFormatter,
    redact,
    redact_log_handlers,
    secret_values,
)

TOKEN = "ghp_exampleexampleexample01"
KEY = "crsr_exampleexampleexample02"


def test_redact_names_the_secret_it_replaced() -> None:
    text = f"cloning with {TOKEN} and {KEY}"
    assert redact(text, {"GH_TOKEN": TOKEN, "CURSOR_API_KEY": KEY}) == (
        "cloning with [redacted:GH_TOKEN] and [redacted:CURSOR_API_KEY]"
    )


def test_short_values_are_left_alone() -> None:
    assert redact("flag is 1 and on", {"DEV_TOKEN": "1", "OTHER_TOKEN": "on"}) == (
        "flag is 1 and on"
    )


def test_a_longer_secret_is_replaced_before_one_it_contains() -> None:
    values = {"SHORT_TOKEN": "abcdefgh", "LONG_TOKEN": "abcdefgh-and-more"}
    assert redact("x abcdefgh-and-more y", values) == "x [redacted:LONG_TOKEN] y"


def test_secret_values_read_files_and_variables(tmp_path) -> None:
    (tmp_path / "CURSOR_API_KEY").write_text(KEY + "\n", encoding="utf-8")
    env = {ENV_SECRETS_DIR: str(tmp_path), "GITHUB_TOKEN": TOKEN}
    found = secret_values(env)
    assert found["CURSOR_API_KEY"] == KEY
    assert found["GITHUB_TOKEN"] == TOKEN
    assert found["GH_TOKEN"] == TOKEN


def test_the_live_value_set_follows_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("GH_TOKEN", TOKEN)
    assert redact(f"token={TOKEN}") == "token=[redacted:GH_TOKEN]"
    monkeypatch.setenv("GH_TOKEN", "a-different-token-value")
    assert redact(f"token={TOKEN}") == f"token={TOKEN}"
    assert redact("a-different-token-value") == "[redacted:GH_TOKEN]"


def test_formatter_redacts_messages_and_tracebacks(monkeypatch) -> None:
    monkeypatch.setenv("GH_TOKEN", TOKEN)
    formatter = RedactingFormatter("%(levelname)s %(message)s")
    try:
        raise RuntimeError(f"401 for https://x-access-token:{TOKEN}@github.com/o/r")
    except RuntimeError as exc:
        record = logging.LogRecord(
            "t", logging.ERROR, __file__, 1, "push failed: %s", (TOKEN,), (type(exc), exc, exc.__traceback__)
        )
    text = formatter.format(record)
    assert TOKEN not in text
    assert "push failed: [redacted:GH_TOKEN]" in text
    assert "x-access-token:[redacted:GH_TOKEN]@github.com" in text


def test_redact_log_handlers_wraps_each_handler_once(monkeypatch) -> None:
    monkeypatch.setenv("CURSOR_API_KEY", KEY)
    logger = logging.getLogger("samdesk.test.redaction")
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("<%(message)s>"))
    logger.addHandler(handler)
    try:
        redact_log_handlers(logger)
        first = handler.formatter
        redact_log_handlers(logger)
        assert handler.formatter is first
        record = logging.LogRecord("t", logging.INFO, __file__, 1, "key %s", (KEY,), None)
        assert handler.format(record) == "<key [redacted:CURSOR_API_KEY]>"
    finally:
        logger.removeHandler(handler)


def test_traces_are_redacted(monkeypatch, tmp_path) -> None:
    """Redis gets the record first. The file is only the fallback, and both are redacted."""
    from samdesk_contracts.trace import TraceFile

    monkeypatch.setenv("GH_TOKEN", TOKEN)
    command = f"git push https://{TOKEN}@github.com/o/r"
    path = tmp_path / "agent.jsonl"

    class _Redis:
        def __init__(self) -> None:
            self.entries: list[dict[str, str]] = []

        def xadd(self, stream, entry, maxlen=None, approximate=None):
            self.entries.append(dict(entry))
            return "1-0"

    redis = _Redis()
    TraceFile(path, "agent-1", client=redis).write("tool", command=command)
    assert not path.exists()
    assert redis.entries
    published = redis.entries[0]["record"]
    assert TOKEN not in published
    assert "[redacted:GH_TOKEN]" in json.loads(published)["command"]

    class _Down:
        def xadd(self, stream, entry, maxlen=None, approximate=None):
            raise ConnectionError("down")

    TraceFile(path, "agent-1", client=_Down()).write("tool", command=command)
    filed = path.read_text(encoding="utf-8")
    assert TOKEN not in filed
    assert "[redacted:GH_TOKEN]" in json.loads(filed)["command"]
