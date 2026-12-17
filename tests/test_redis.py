"""REDIS_URL names the database SamDesk occupies."""

import logging

import pytest
from samdesk_contracts import (
    DEFAULT_REDIS_URL,
    dev_flush_mode_enabled,
    flush_live_redis,
    redis_url_db,
    redis_url_with_db,
    resolve_factory_redis_url,
    resolve_redis_url,
)


def test_default_redis_url_uses_ipv4_loopback() -> None:
    assert DEFAULT_REDIS_URL == "redis://127.0.0.1:6379/0"


def test_warns_on_localhost_redis_on_windows(monkeypatch, caplog) -> None:
    import samdesk_contracts.supervisor_client as sc

    monkeypatch.setattr(sc, "_localhost_redis_warned", False)
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.setattr(sc.sys, "platform", "win32")

    with caplog.at_level(logging.WARNING, logger="samdesk.redis"):
        assert resolve_redis_url() == "redis://localhost:6379/0"
    assert "127.0.0.1" in caplog.text

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="samdesk.redis"):
        resolve_redis_url()
    assert "127.0.0.1" not in caplog.text


def test_no_localhost_warning_off_windows(monkeypatch, caplog) -> None:
    import samdesk_contracts.supervisor_client as sc

    monkeypatch.setattr(sc, "_localhost_redis_warned", False)
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.setattr(sc.sys, "platform", "linux")

    with caplog.at_level(logging.WARNING, logger="samdesk.redis"):
        resolve_redis_url()
    assert "127.0.0.1" not in caplog.text


def test_url_helpers_round_trip() -> None:
    url = redis_url_with_db("redis://localhost:6379/0", 4)
    assert redis_url_db(url) == 4


def test_redis_url_with_auth_preserves_host_and_db() -> None:
    from samdesk_contracts import redis_url_with_auth

    url = redis_url_with_auth(
        "redis://host.docker.internal:6379/0", "samdesk", "s3cret"
    )
    assert url == "redis://samdesk:s3cret@host.docker.internal:6379/0"


def test_factory_url_prefers_the_dedicated_env(monkeypatch) -> None:
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.setenv(
        "SAMDESK_FACTORY_REDIS_URL", "redis://host.docker.internal:6379/0"
    )
    assert resolve_factory_redis_url() == "redis://host.docker.internal:6379/0"
    monkeypatch.delenv("SAMDESK_FACTORY_REDIS_URL")
    assert resolve_factory_redis_url().endswith("/0")


def test_control_streams_are_capped() -> None:
    from samdesk_contracts.supervisor_client import (
        CONTROL_STREAM_MAXLEN,
        SupervisorClient,
    )

    class _Bus:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        def xadd(self, stream, fields, **kwargs):
            _ = stream, fields
            self.calls.append(kwargs)
            return "1-0"

    client = SupervisorClient.__new__(SupervisorClient)
    client.redis = _Bus()
    client.launch_node("Pulse")
    client.kill_node("Pulse", "uid")
    assert client.redis.calls == [
        {"maxlen": CONTROL_STREAM_MAXLEN, "approximate": True},
        {"maxlen": CONTROL_STREAM_MAXLEN, "approximate": True},
    ]


def test_supervisor_on_wire_key_names() -> None:
    from samdesk_contracts.supervisor_client import (
        KILLREQUEST_STREAM,
        LAUNCHREQUEST_STREAM,
        SUPERVISOR_ALIVE_KEY,
        SUPERVISOR_SINGLETON_KEY,
    )

    assert SUPERVISOR_ALIVE_KEY == "SUPERVISOR:ALIVE"
    assert SUPERVISOR_SINGLETON_KEY == "SUPERVISOR:SINGLETON"
    assert LAUNCHREQUEST_STREAM == "SUPERVISOR:LAUNCHREQUEST"
    assert KILLREQUEST_STREAM == "SUPERVISOR:KILLREQUEST"


def test_redis_connect_uses_the_url_db() -> None:
    from samdesk_contracts import redis_connect

    client = redis_connect("redis://localhost:6379/3")
    assert client.connection_pool.connection_kwargs.get("db") == 3


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "Yes", "on", "On"])
def test_dev_flush_mode_enabled_truthy(monkeypatch, value: str) -> None:
    monkeypatch.setenv("DEV_FLUSH_MODE", value)
    assert dev_flush_mode_enabled() is True


@pytest.mark.parametrize("value", ["0", "false", "FALSE", "no", "off", "Off"])
def test_dev_flush_mode_enabled_falsey(monkeypatch, value: str) -> None:
    monkeypatch.setenv("DEV_FLUSH_MODE", value)
    assert dev_flush_mode_enabled() is False


@pytest.mark.parametrize("value", ["2", "maybe", "enabled"])
def test_dev_flush_mode_enabled_unknown_is_off(monkeypatch, value: str) -> None:
    monkeypatch.setenv("DEV_FLUSH_MODE", value)
    assert dev_flush_mode_enabled() is False


def test_dev_flush_mode_enabled_off_when_unset(monkeypatch) -> None:
    monkeypatch.delenv("DEV_FLUSH_MODE", raising=False)
    assert dev_flush_mode_enabled() is False


def test_dev_flush_mode_enabled_off_when_empty(monkeypatch) -> None:
    monkeypatch.setenv("DEV_FLUSH_MODE", "")
    assert dev_flush_mode_enabled() is False


def test_flush_live_redis_flushes_once(monkeypatch) -> None:
    flushed: list[int] = []
    closed: list[int] = []

    class _FakeClient:
        def flushdb(self) -> None:
            flushed.append(1)

        def close(self) -> None:
            closed.append(1)

    def _fake_connect(_url=None, **_kwargs):
        return _FakeClient()

    def _forbid_real_redis(*_args, **_kwargs):
        raise AssertionError("test must not open a real Redis client")

    monkeypatch.setattr(
        "samdesk_contracts.supervisor_client.redis_connect", _fake_connect
    )
    monkeypatch.setattr(
        "samdesk_contracts.supervisor_client.redis.Redis.from_url",
        _forbid_real_redis,
    )
    flush_live_redis("redis://localhost:6379/0")
    assert flushed == [1]
    assert closed == [1]
