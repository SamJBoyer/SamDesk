"""Git's own poll is the one timer on the shared GitHub token."""

from __future__ import annotations

import queue
import threading
import time
import urllib.error
import urllib.request
from io import BytesIO

from gh_access_app import (
    COLOR_OK,
    COLOR_WARN,
    PARAM_GIT_URL,
    POLL_BACKOFF_SEC,
    POLL_INTERVAL_SEC,
    POLL_MAX_BACKOFF_SEC,
    GhAccessNode,
    poll_wait_sec,
)
from samdesk_contracts.human_gate import GitHubResult

URL = "https://github.com/acme/widgets"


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


def test_stale_poll_does_not_repaint_a_new_url() -> None:
    node = GhAccessNode({PARAM_GIT_URL: URL})
    seen: list[tuple] = []
    node._set_conn_light = seen.append
    node._ui_queue.put(("conn", (1, 0, 0, 255), "https://github.com/acme/old"))
    node._ui_queue.put(("conn", COLOR_OK, URL))
    node._drain_ui_queue()
    assert seen == [COLOR_OK]


def test_git_poll_sends_if_none_match_and_accepts_a_304(monkeypatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "s3cret")
    monkeypatch.setattr("gh_access_app.POLL_INTERVAL_SEC", 0.05)
    seen: list[tuple[str, str]] = []
    done = threading.Event()

    def fake_urlopen(request, timeout=None):
        _ = timeout
        headers = {key.lower(): value for key, value in request.header_items()}
        match = headers.get("if-none-match", "")
        url = request.full_url
        seen.append((url, match))
        repo = "https://api.github.com/repos/acme/widgets"
        if url.split("?", 1)[0] == f"{repo}/branches":
            if match:
                raise urllib.error.HTTPError(
                    url,
                    304,
                    "Not Modified",
                    hdrs=_message({"ETag": 'W/"branches"', "X-RateLimit-Remaining": "4998"}),
                    fp=BytesIO(b""),
                )
            return _Response(
                b'[{"name": "dev"}, {"name": "main"}]',
                _message({"ETag": 'W/"branches"', "X-RateLimit-Remaining": "4998"}),
            )
        assert url == repo
        if match:
            done.set()
            raise urllib.error.HTTPError(
                url,
                304,
                "Not Modified",
                hdrs=_message({"ETag": 'W/"abc"', "X-RateLimit-Remaining": "4999"}),
                fp=BytesIO(b""),
            )
        return _Response(
            b'{"id": 1}',
            _message({"ETag": 'W/"abc"', "X-RateLimit-Remaining": "4999"}),
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    node = GhAccessNode({PARAM_GIT_URL: URL})
    node._start_services()
    try:
        assert done.wait(2)
    finally:
        node.shutdown()
    repo_matches = [match for url, match in seen if url.endswith("/acme/widgets")]
    assert repo_matches[0] == ""
    assert repo_matches[1] == 'W/"abc"'
    assert any("/branches" in url for url, _match in seen)
    colors = _colors(node)
    assert COLOR_OK in colors


def test_git_poll_does_not_retry_a_rate_limit_every_tick(monkeypatch) -> None:
    monkeypatch.setattr("gh_access_app.POLL_INTERVAL_SEC", 0.05)
    calls: list[str] = []
    started = threading.Event()

    def fake(owner, repo, *, api=None, if_none_match=""):
        _ = owner, repo, api
        calls.append(if_none_match)
        started.set()
        return GitHubResult(
            (False, "HTTP 403: Rate limit exceeded"),
            rate_limited=True,
            remaining=0,
            reset_at=int(time.time()) + 3600,
        )

    monkeypatch.setattr("gh_access_app.check_repo", fake)
    node = GhAccessNode({PARAM_GIT_URL: URL})
    node._start_services()
    try:
        assert started.wait(2)
        time.sleep(0.3)
    finally:
        node.shutdown()
    assert calls == [""]
    assert _colors(node) == [COLOR_WARN]


def test_git_poll_wakes_when_the_url_changes(monkeypatch) -> None:
    calls: list[str] = []
    first = threading.Event()

    def fake(owner, repo, *, api=None, if_none_match=""):
        _ = owner, api, if_none_match
        calls.append(repo)
        if len(calls) == 1:
            first.set()
            return GitHubResult(
                (False, "HTTP 403: Rate limit exceeded"),
                rate_limited=True,
                remaining=0,
                reset_at=int(time.time()) + 3600,
            )
        return GitHubResult((True, ""), etag='W/"z"', remaining=4000)

    monkeypatch.setattr("gh_access_app.check_repo", fake)
    monkeypatch.setattr(
        "gh_access_app.list_branches",
        lambda *args, **kwargs: GitHubResult((True, ["main"], ""), etag='W/"b"', remaining=4000),
    )
    node = GhAccessNode({PARAM_GIT_URL: URL})
    node._start_services()
    try:
        assert first.wait(2)
        with node._lock:
            node._current_repo_url = "https://github.com/acme/other"
            node._etag = ""
            node._etag_url = ""
        node._wake.set()
        deadline = time.time() + 2
        while time.time() < deadline and (not calls or calls[-1] != "other"):
            time.sleep(0.05)
        assert "other" in calls
    finally:
        node.shutdown()


def _colors(node: GhAccessNode) -> list:
    found = []
    while True:
        try:
            item = node._ui_queue.get_nowait()
        except queue.Empty:
            return found
        found.append(item[1])


def _message(fields: dict[str, str]):
    from email.message import Message

    message = Message()
    for key, value in fields.items():
        message[key] = value
    return message


class _Response:
    def __init__(self, raw: bytes, headers) -> None:
        self._raw = raw
        self.headers = headers

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *exc: object) -> None:
        return None
