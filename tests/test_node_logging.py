"""BE session transcripts stay free of per-request HTTP client lines."""

from __future__ import annotations

import logging
from pathlib import Path

from samdesk_contracts.node_logging import configure_node_logging

_HTTP_LOGGERS = (
    "httpx",
    "httpx._client",
    "httpcore",
    "httpcore.http11",
    "httpcore.connection",
)


def test_configure_node_logging_drops_http_client_info(tmp_path: Path, monkeypatch) -> None:
    """cursor-sdk's ListRuns poll must not land in the session file.

    Session 2026-10-10T21-18-33Z: 622 of 763 lines in CursorRemoteFactory.md were
    ``httpx: HTTP Request: POST …``. The root logger is INFO, and these
    libraries log every request at INFO unless something raises them.
    """
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    root = logging.getLogger()
    path = tmp_path / "CursorCloudFactory.md"
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(name)s: %(message)s"))
    previous_root = root.level
    previous_levels = {name: logging.getLogger(name).level for name in _HTTP_LOGGERS}
    saved_formatters = [(item, item.formatter) for item in root.handlers]
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    try:
        for name in _HTTP_LOGGERS:
            logging.getLogger(name).setLevel(logging.NOTSET)
        configure_node_logging("CursorCloudFactory")
        logging.getLogger("httpx").info(
            "HTTP Request: POST https://api.cursor.com/aiserver.v1.AgentService/ListRuns"
        )
        logging.getLogger("httpx._client").info(
            "HTTP Request: POST https://api.cursor.com/aiserver.v1.AgentService/ListRuns"
        )
        logging.getLogger("httpcore").info("connect_tcp.started")
        logging.getLogger("httpcore.http11").info("receive_response_headers.complete")
        logging.getLogger("httpcore.connection").info("close.started")
        logging.getLogger("CursorCloudFactory").info("run bc-1 status=running")
        logging.getLogger("httpx").warning("HTTP connection dropped")
        handler.flush()
        assert logging.getLogger("httpx").level == logging.WARNING
        assert logging.getLogger("httpcore").level == logging.WARNING
        assert not logging.getLogger("httpx._client").isEnabledFor(logging.INFO)
        assert logging.getLogger("httpx").isEnabledFor(logging.WARNING)
    finally:
        root.setLevel(previous_root)
        root.removeHandler(handler)
        handler.close()
        for name, level in previous_levels.items():
            logging.getLogger(name).setLevel(level)
        for item, formatter in saved_formatters:
            item.setFormatter(formatter)

    text = path.read_text(encoding="utf-8")
    assert "ListRuns" not in text
    assert "connect_tcp" not in text
    assert "receive_response_headers" not in text
    assert "close.started" not in text
    assert "CursorCloudFactory: run bc-1 status=running" in text
    assert "httpx: HTTP connection dropped" in text
