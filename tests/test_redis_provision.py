"""Supervisor Redis provision matches the current REDIS_URL contract.

Attach when the URL already answers. Docker auto-provision is loopback-only,
Insight is opt-in, and a probe must not hang or leak a client.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from megadesk_contracts.supervisor_client import DEFAULT_REDIS_URL, redis_url_host_port


def test_default_redis_url_is_loopback_6379() -> None:
    host, port = redis_url_host_port(DEFAULT_REDIS_URL)
    assert host in {"localhost", "127.0.0.1"}
    assert port == 6379


def test_redis_publish_args_bind_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    from supervisor.redis_provision import _redis_publish_args

    monkeypatch.delenv("REDIS_PASSWORD", raising=False)
    host, port = redis_url_host_port(DEFAULT_REDIS_URL)
    args = _redis_publish_args(port)
    assert "-p" in args
    publish = args[args.index("-p") + 1]
    assert publish == f"127.0.0.1:{port}:6379"
    assert "0.0.0.0" not in publish
    assert args[-1] == "redis:7"


def test_redis_publish_args_requirepass_only_when_provisioning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from supervisor.redis_provision import _redis_publish_args

    host, port = redis_url_host_port(DEFAULT_REDIS_URL)
    monkeypatch.setenv("REDIS_PASSWORD", "operator-secret")
    args = _redis_publish_args(port)
    assert args[:2] == ["-p", f"127.0.0.1:{port}:6379"]
    assert "--requirepass" in args
    assert args[args.index("--requirepass") + 1] == "operator-secret"
    assert "redis:7" in args


def test_insight_is_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    from supervisor import redis_provision as provision

    monkeypatch.delenv("MEGADESK_REDIS_INSIGHT", raising=False)
    assert provision.redis_insight_enabled() is False
    monkeypatch.setenv("MEGADESK_REDIS_INSIGHT", "0")
    assert provision.redis_insight_enabled() is False
    monkeypatch.setenv("MEGADESK_REDIS_INSIGHT", "1")
    assert provision.redis_insight_enabled() is True


def test_insight_starts_only_when_opted_in(monkeypatch: pytest.MonkeyPatch) -> None:
    from supervisor import redis_provision as provision

    started: list[tuple[str, list[str]]] = []

    def fake_ensure(name: str, run_args: list[str], **_kwargs: object) -> None:
        started.append((name, run_args))

    monkeypatch.setenv("MEGADESK_REDIS_INSIGHT", "1")
    monkeypatch.setattr(provision, "ping_redis", lambda url=None: False)
    monkeypatch.setattr(provision, "_docker_available", lambda: True)
    monkeypatch.setattr(provision, "_ensure_container", fake_ensure)
    with patch.object(provision.time, "time", side_effect=[0, 40]):
        with pytest.raises(RuntimeError, match="never became reachable"):
            provision.provision_redis(DEFAULT_REDIS_URL)

    names = [name for name, _args in started]
    assert provision.REDIS_CONTAINER in names
    assert provision.INSIGHTS_CONTAINER in names
    insight_args = next(
        args for name, args in started if name == provision.INSIGHTS_CONTAINER
    )
    publish = insight_args[insight_args.index("-p") + 1]
    assert publish == "127.0.0.1:5540:5540"


def test_insight_stays_off_on_the_provision_path(monkeypatch: pytest.MonkeyPatch) -> None:
    from supervisor import redis_provision as provision

    started: list[str] = []

    def fake_ensure(name: str, run_args: list[str], **_kwargs: object) -> None:
        started.append(name)

    monkeypatch.delenv("MEGADESK_REDIS_INSIGHT", raising=False)
    monkeypatch.setattr(provision, "ping_redis", lambda url=None: False)
    monkeypatch.setattr(provision, "_docker_available", lambda: True)
    monkeypatch.setattr(provision, "_ensure_container", fake_ensure)
    with patch.object(provision.time, "time", side_effect=[0, 40]):
        with pytest.raises(RuntimeError, match="never became reachable"):
            provision.provision_redis(DEFAULT_REDIS_URL)

    assert provision.REDIS_CONTAINER in started
    assert provision.INSIGHTS_CONTAINER not in started


def test_provision_attaches_without_docker_when_url_is_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from supervisor import redis_provision as provision

    started: list[str] = []

    def fake_ensure(name: str, run_args: list[str], **_kwargs: object) -> None:
        started.append(name)

    monkeypatch.setattr(provision, "ping_redis", lambda url=None: True)
    monkeypatch.setattr(provision, "_docker_available", lambda: False)
    monkeypatch.setattr(provision, "_ensure_container", fake_ensure)
    monkeypatch.setattr(provision, "connect_handles", lambda url=None: "handles")

    assert provision.provision_redis(DEFAULT_REDIS_URL) == "handles"
    assert started == []


def test_provision_does_not_start_docker_when_url_already_pongs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reachable REDIS_URL wins; Docker is not started beside it."""
    from supervisor import redis_provision as provision

    started: list[str] = []

    def fake_ensure(name: str, run_args: list[str], **_kwargs: object) -> None:
        started.append(name)

    monkeypatch.setattr(provision, "ping_redis", lambda url=None: True)
    monkeypatch.setattr(provision, "_docker_available", lambda: True)
    monkeypatch.setattr(provision, "_ensure_container", fake_ensure)
    monkeypatch.setattr(provision, "connect_handles", lambda url=None: "handles")

    assert provision.provision_redis(DEFAULT_REDIS_URL) == "handles"
    assert started == []


def test_provision_refuses_a_remote_host_when_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from supervisor import redis_provision as provision

    started: list[str] = []

    def fake_ensure(name: str, run_args: list[str], **_kwargs: object) -> None:
        started.append(name)

    monkeypatch.setattr(provision, "ping_redis", lambda url=None: False)
    monkeypatch.setattr(provision, "_docker_available", lambda: True)
    monkeypatch.setattr(provision, "_ensure_container", fake_ensure)

    with pytest.raises(RuntimeError, match="not reachable"):
        provision.provision_redis("redis://redis.example:6379/0")
    assert started == []


def test_provision_raises_when_docker_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from supervisor import redis_provision as provision

    monkeypatch.setattr(provision, "ping_redis", lambda url=None: False)
    monkeypatch.setattr(provision, "_docker_available", lambda: False)

    with pytest.raises(RuntimeError, match="Docker is unavailable"):
        provision.provision_redis(DEFAULT_REDIS_URL)


def test_ping_redis_times_out_and_closes(monkeypatch: pytest.MonkeyPatch) -> None:
    from supervisor import redis_provision as provision

    closed: list[int] = []
    kwargs_seen: dict[str, object] = {}

    class _Client:
        def ping(self) -> bool:
            return True

        def close(self) -> None:
            closed.append(1)

    def fake_connect(url=None, **kwargs):
        kwargs_seen.update(kwargs)
        return _Client()

    monkeypatch.setattr(provision, "redis_connect", fake_connect)
    assert provision.ping_redis("redis://127.0.0.1:6379/0", timeout=0.25) is True
    assert kwargs_seen.get("socket_connect_timeout") == 0.25
    assert kwargs_seen.get("socket_timeout") == 0.25
    assert closed == [1]


def test_ping_redis_closes_after_a_failed_ping(monkeypatch: pytest.MonkeyPatch) -> None:
    from supervisor import redis_provision as provision

    closed: list[int] = []

    class _Client:
        def ping(self) -> bool:
            raise TimeoutError("wedged")

        def close(self) -> None:
            closed.append(1)

    monkeypatch.setattr(provision, "redis_connect", lambda *a, **k: _Client())
    assert provision.ping_redis(DEFAULT_REDIS_URL) is False
    assert closed == [1]


def test_start_redis_script_defaults_to_ipv4_loopback() -> None:
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / "scripts" / "start_redis.py").read_text(
        encoding="utf-8"
    )
    assert "redis://127.0.0.1:6379/0" in text
    assert "redis://localhost:6379/0" not in text
