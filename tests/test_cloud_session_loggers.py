"""CursorRemoteFactory session lines use CursorRemoteFactory loggers, not CursorCloudFactory's."""

from __future__ import annotations

import logging

import pytest


def test_cloud_remote_startup_uses_its_manager_logger(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("samdesk_contracts.node_should_stop", lambda: True)
    from CloudRemoteManager.manager import CloudRemoteManager

    manager = CloudRemoteManager(machines=lambda: [], input_id="remote-input")
    with caplog.at_level(logging.INFO, logger="CursorRemoteFactory.manager"):
        manager.run_forever()
    ups = [record for record in caplog.records if " up:" in record.getMessage()]
    assert [record.name for record in ups] == ["CursorRemoteFactory.manager"]
    assert ups[0].getMessage().startswith("CloudRemoteManager up:")


def test_cloud_factory_startup_keeps_its_manager_logger(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("samdesk_contracts.node_should_stop", lambda: True)
    from CloudFactoryManager.manager import CloudFactoryManager

    manager = CloudFactoryManager(input_id="factory-input")
    with caplog.at_level(logging.INFO, logger="CursorCloudFactory.manager"):
        manager.run_forever()
    ups = [record for record in caplog.records if " up:" in record.getMessage()]
    assert [record.name for record in ups] == ["CursorCloudFactory.manager"]
    assert ups[0].getMessage().startswith("CloudFactoryManager up:")


def test_inherited_manager_lines_use_the_remote_logger(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from CloudRemoteManager.manager import CloudRemoteManager

    manager = CloudRemoteManager(machines=lambda: [], input_id="remote-input")
    with caplog.at_level(logging.ERROR, logger="CursorRemoteFactory.manager"):
        assert manager.handle_order("1-0", {}) is False
    assert caplog.records
    assert {record.name for record in caplog.records} == {"CursorRemoteFactory.manager"}
    assert "Unusable WORK" in caplog.text


def test_remote_session_lines_use_cloud_remote_runtime(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from CloudFactoryManager.transcript import Transcript
    from CloudRemoteManager.runtime import CursorRemoteFactory

    factory = CursorRemoteFactory(api_key="key")
    follower = Transcript(factory, "bc-12345678abcdef", "run-1", None)
    with caplog.at_level(logging.INFO, logger="CursorRemoteFactory.runtime"):
        follower._emit("status", "running")
    assert [(record.name, record.getMessage()) for record in caplog.records] == [
        ("CursorRemoteFactory.runtime", "78abcdef status running")
    ]


def test_a_factory_without_log_name_stays_on_cloud_factory_runtime(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from CloudFactoryManager.transcript import Transcript

    follower = Transcript(object(), "bc-12345678abcdef", "run-1", None)
    with caplog.at_level(logging.INFO, logger="CursorCloudFactory.runtime"):
        follower._emit("status", "running")
    assert [(record.name, record.getMessage()) for record in caplog.records] == [
        ("CursorCloudFactory.runtime", "78abcdef status running")
    ]


def test_base_branch_line_uses_the_passed_logger(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from CloudFactoryManager.runtime import cloud_launch_options

    monkeypatch.setattr(
        "CloudFactoryManager.runtime.fetch_remote_head_names",
        lambda repo_url: {"main"},
    )
    remote = logging.getLogger("CursorRemoteFactory.runtime")
    with caplog.at_level(logging.INFO, logger="CursorRemoteFactory.runtime"):
        options = cloud_launch_options(
            repo_url="https://github.com/acme/widgets",
            logger=remote,
        )
    assert options["repos"][0]["startingRef"] == "main"
    assert any(
        record.name == "CursorRemoteFactory.runtime"
        and "Selected base branch main" in record.getMessage()
        for record in caplog.records
    )
    assert not any(record.name == "CursorCloudFactory.runtime" for record in caplog.records)


def test_a_remote_launch_logs_on_cloud_remote_runtime(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import asyncio
    from types import SimpleNamespace

    import CloudFactoryManager.runtime as runtime_mod
    from CloudRemoteManager.runtime import CursorRemoteFactory
    from samdesk_contracts import RunHandle

    runtime = CursorRemoteFactory(api_key="key")

    def spy(**kwargs):
        assert kwargs["logger"] is runtime.log
        kwargs["logger"].info("Selected base branch dev for %s", kwargs["repo_url"])
        return {
            "repos": [{"url": kwargs["repo_url"], "startingRef": "dev"}],
            "auto_create_pr": True,
            "skip_reviewer_request": True,
        }

    async def confirm(_url: str) -> None:
        return None

    async def launched(**_kwargs):
        return RunHandle(run_key="bc-remote01", run_id="run-1")

    monkeypatch.setattr(runtime_mod, "cloud_launch_options", spy)
    monkeypatch.setattr(runtime, "_confirm_repo_connected", confirm)
    monkeypatch.setattr(runtime, "_async_launch", launched)
    monkeypatch.setattr(runtime, "_run", lambda coro: asyncio.run(coro))
    monkeypatch.setattr(runtime, "_options_cls", lambda: SimpleNamespace)

    with caplog.at_level(logging.INFO, logger="CursorRemoteFactory.runtime"):
        handle = runtime.launch(
            {
                "repo_url": "https://github.com/acme/widgets",
                "instructions": "Fix the log tags.",
                "title": "Log tags",
                "machine": "devbox",
            }
        )
    assert handle == RunHandle(run_key="bc-remote01", run_id="run-1")
    assert {record.name for record in caplog.records} == {"CursorRemoteFactory.runtime"}
    assert "Selected base branch dev" in caplog.text
    assert "Launching cloud agent" in caplog.text
    assert "machine=devbox" in caplog.text
