"""The repo poll is the one timer on the shared GitHub token.

The wait arithmetic lives in ``gh_access_model`` (the view re-exports it). The
poll itself (ETags, rate limits, waking on a new URL, stale answers) runs in
the model; ``tests/test_github_source_models.py`` drives it headless.
"""

from __future__ import annotations

from gh_access_app import (
    POLL_BACKOFF_SEC,
    POLL_INTERVAL_SEC,
    POLL_MAX_BACKOFF_SEC,
    poll_wait_sec,
)


def test_poll_wait_stays_short_when_the_next_check_is_conditional() -> None:
    assert poll_wait_sec() == POLL_INTERVAL_SEC
    assert poll_wait_sec(remaining=5000, has_etag=True) == POLL_INTERVAL_SEC
    assert poll_wait_sec(remaining=10, has_etag=True) == POLL_INTERVAL_SEC
    assert poll_wait_sec(remaining=10, has_etag=False) == POLL_BACKOFF_SEC
    assert poll_wait_sec(failed=True, has_etag=True) == POLL_BACKOFF_SEC


def test_poll_wait_honors_the_rate_limit_reset() -> None:
    now = 1_700_000_000
    assert (
        poll_wait_sec(rate_limited=True, reset_at=now + 100, now=now) == 100
    )
    assert (
        poll_wait_sec(rate_limited=True, reset_at=now - 5, now=now)
        == POLL_BACKOFF_SEC
    )
    assert (
        poll_wait_sec(rate_limited=True, reset_at=now + 9000, now=now)
        == POLL_MAX_BACKOFF_SEC
    )
    assert poll_wait_sec(rate_limited=True, retry_after=15, now=now) == 15
    assert (
        poll_wait_sec(rate_limited=True, retry_after=1, now=now) == POLL_INTERVAL_SEC
    )
