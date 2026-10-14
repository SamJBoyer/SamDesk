"""Plain pytest must not FLUSHDB the compose bus."""

from samdesk_contracts.supervisor_client import DEFAULT_REDIS_URL

from conftest import (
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
        "redis://samdesk-test-redis:6379/0",
        "redis://example.test:6379/0",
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
    url = "redis://samdesk-test-redis:6379/0"
    assert redis_url_for_tests(url) == url
    assert redis_url_for_tests(FENCED_REDIS_URL) == FENCED_REDIS_URL


def test_the_url_this_process_would_flush_is_not_the_compose_bus() -> None:
    chosen = redis_url_for_tests()
    assert not _is_live_compose_redis(chosen)
    if not _EXPLICIT_REDIS_URL or _is_live_compose_redis(_EXPLICIT_REDIS_URL):
        assert chosen == FENCED_REDIS_URL
