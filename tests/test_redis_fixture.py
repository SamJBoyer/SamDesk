"""Plain pytest must not FLUSHDB the compose bus."""

import pytest

from samdesk_contracts.supervisor_client import DEFAULT_REDIS_URL, resolve_factory_redis_url

from conftest import (
    CLOSED_REDIS_URL,
    FENCED_REDIS_URL,
    _EXPLICIT_REDIS_URL,
    _is_live_compose_redis,
    redis_url_for_tests,
)


def test_compose_bus_urls_are_live() -> None:
    live = (
        DEFAULT_REDIS_URL,
        "redis://127.0.0.1:6379/0",
        "redis://127.0.0.1:6379",
        "redis://127.0.0.1:6379/1",
        "redis://localhost:6379/0",
        "redis://[::1]:6379/0",
        "redis://redis:6379/0",
        "redis://Redis:6379/0",
        "redis://:secret@127.0.0.1:6379/0",
        "  redis://redis:6379/0  ",
    )
    for url in live:
        assert _is_live_compose_redis(url), url


def test_other_servers_are_not_the_compose_bus() -> None:
    safe = (
        "",
        FENCED_REDIS_URL,
        "redis://127.0.0.1:6390/0",
        "redis://127.0.0.1:6380/0",
        "redis://samdesk-test-redis:6380/0",
        "redis://example.test:6391/0",
    )
    for url in safe:
        assert not _is_live_compose_redis(url), url


def test_unset_or_compose_url_stays_on_the_fenced_port() -> None:
    assert redis_url_for_tests("") == FENCED_REDIS_URL
    assert redis_url_for_tests("   ") == FENCED_REDIS_URL
    assert redis_url_for_tests(DEFAULT_REDIS_URL) == FENCED_REDIS_URL
    assert redis_url_for_tests("redis://redis:6379/0") == FENCED_REDIS_URL
    assert redis_url_for_tests("redis://localhost:6379/1") == FENCED_REDIS_URL


def test_an_explicit_throwaway_server_is_kept() -> None:
    url = "redis://samdesk-test-redis:6380/0"
    assert redis_url_for_tests(url) == url
    assert redis_url_for_tests(FENCED_REDIS_URL) == FENCED_REDIS_URL


def test_the_url_this_process_would_flush_is_not_the_compose_bus() -> None:
    chosen = redis_url_for_tests()
    assert not _is_live_compose_redis(chosen)
    if not _EXPLICIT_REDIS_URL or _is_live_compose_redis(_EXPLICIT_REDIS_URL):
        assert chosen == FENCED_REDIS_URL


# Every way a process can name the compose bus (published port 6379), plus
# unix sockets, which cannot be proven off the bus.
BYPASS_URLS = (
    "redis://localhost.:6379/0",
    "redis://127.0.0.2:6379/0",
    "redis://127.1:6379/0",
    "redis://0.0.0.0:6379/0",
    "redis://[::ffff:127.0.0.1]:6379/0",
    "redis://host.docker.internal:6379/0",
    "redis://canvas:6379/0",
    "redis://samdesk-canvas:6379/5",
    "redis://example.test:6379/0",
    "redis://user:pw@10.0.0.5:6379/0",
    "rediss://canvas:6379/0",
    # Port omitted: the default for the scheme is 6379.
    "redis://canvas/0",
    "redis://127.0.0.1",
    "redis://host.docker.internal",
    "rediss://redis",
    "redis://localhost.",
    # Unix sockets, whatever the path.
    "unix:///var/run/redis.sock",
    "unix:///tmp/redis.sock?db=2",
    "unix://@/tmp/redis.sock",
    "redis+unix:///tmp/redis.sock",
    # Not a URL redis-py accepts: never proven safe.
    "127.0.0.1",
    "http://127.0.0.1:6391/0",
    "redis://127.0.0.1:notaport/0",
    "redis://127.0.0.1:99999999/0",
)


@pytest.mark.parametrize("url", BYPASS_URLS)
def test_any_host_on_port_6379_or_a_unix_socket_is_refused(url: str) -> None:
    assert _is_live_compose_redis(url), url
    assert redis_url_for_tests(url) == FENCED_REDIS_URL


# Throwaway servers other agents start (6391..6395), the fenced port, a closed
# port, and a custom port on any host stay usable.
THROWAWAY_URLS = (
    "redis://127.0.0.1:6391/0",
    "redis://127.0.0.1:6392/0",
    "redis://127.0.0.1:6393/0",
    "redis://127.0.0.1:6394/0",
    "redis://127.0.0.1:6395/0",
    "redis://localhost:6391/0",
    "redis://[::1]:6391/0",
    "redis://canvas:6380/0",
    "rediss://example.test:6380/0",
    "redis://:secret@127.0.0.1:6391/2",
    FENCED_REDIS_URL,
    CLOSED_REDIS_URL,
)


@pytest.mark.parametrize("url", THROWAWAY_URLS)
def test_a_throwaway_port_stays_accepted(url: str) -> None:
    assert not _is_live_compose_redis(url), url
    assert redis_url_for_tests(url) == url


def test_the_autouse_fence_removes_an_inherited_factory_url(monkeypatch) -> None:
    # The autouse fixture already ran; an inherited value would have been
    # dropped, so factory IPC resolves to the fenced REDIS_URL, not the bus.
    import os

    assert "SAMDESK_FACTORY_REDIS_URL" not in os.environ
    assert resolve_factory_redis_url() == FENCED_REDIS_URL


def test_redis_down_names_a_closed_port_for_every_redis_env(redis_down) -> None:
    import os

    assert redis_down == CLOSED_REDIS_URL
    assert os.environ["REDIS_URL"] == CLOSED_REDIS_URL
    assert resolve_factory_redis_url() == CLOSED_REDIS_URL
    assert not _is_live_compose_redis(CLOSED_REDIS_URL)


def test_redis_client_users_are_marked_redis(request) -> None:
    """``pytest_collection_modifyitems`` marks direct and indirect users."""
    from conftest import pytest_collection_modifyitems

    class _Item:
        def __init__(self, fixturenames) -> None:
            self.fixturenames = fixturenames
            self.marks: list = []

        def add_marker(self, mark) -> None:
            self.marks.append(mark.name)

        def get_closest_marker(self, name):
            return None

    direct = _Item(["redis_client"])
    indirect = _Item(["CursorCloudFactory", "redis_client", "fake_cloud_factory"])
    other = _Item(["tmp_path"])
    pytest_collection_modifyitems(request.config, [direct, indirect, other])
    assert "redis" in direct.marks
    assert "redis" in indirect.marks
    assert "redis" not in other.marks


def test_collected_redis_client_tests_carry_the_marker(request) -> None:
    """A real collected item: ``test_redis_client_fixture_user`` below."""
    session = request.session
    item = next(
        (i for i in session.items if i.name == "test_redis_client_fixture_user"),
        None,
    )
    if item is None:
        pytest.skip("target test not collected in this run")
    assert item.get_closest_marker("redis") is not None


def test_redis_client_fixture_user(redis_client) -> None:
    """Only here so the auto-mark has a real item to land on."""
    assert redis_client.ping()