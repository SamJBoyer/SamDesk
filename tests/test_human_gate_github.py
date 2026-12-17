"""Human-gate GitHub reads go through REST, not the ``gh`` CLI."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from io import BytesIO

from samdesk_contracts.human_gate import (
    GITHUB_API_URL,
    GitHubResult,
    MERGE_CHECK_FAILURE,
    MERGE_CHECK_SUCCESS,
    check_repo,
    github_request,
    list_branches,
    list_labeled_issues,
    list_merge_prs,
    list_open_prs,
    list_repo_labels,
)
from samdesk_canvas.testing import FakeGh


class _HttpResponse:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_HttpResponse":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def test_github_request_requires_a_token(monkeypatch) -> None:
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    ok, payload, err = github_request("GET", "/repos/acme/widgets")
    assert not ok and payload is None
    assert "GH_TOKEN" in err


def test_github_request_hits_api_github_with_bearer_token(monkeypatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "s3cret")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    captured: dict[str, str] = {}

    def fake_urlopen(request, timeout=None):
        headers = {key.lower(): value for key, value in request.header_items()}
        captured["url"] = request.full_url
        captured["method"] = request.get_method()
        captured["auth"] = headers.get("authorization", "")
        captured["accept"] = headers.get("accept", "")
        captured["timeout"] = str(timeout)
        return _HttpResponse(b'{"ok": true}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    ok, payload, err = github_request(
        "GET",
        "/repos/acme/widgets/issues",
        query={"state": "open", "labels": "agent-ready", "per_page": 100},
    )
    assert ok and err == ""
    assert payload == {"ok": True}
    assert captured["method"] == "GET"
    assert captured["url"].startswith(
        f"{GITHUB_API_URL}/repos/acme/widgets/issues?"
    )
    assert "labels=agent-ready" in captured["url"]
    assert captured["auth"] == "Bearer s3cret"
    assert "application/vnd.github+json" in captured["accept"]


def test_github_request_surfaces_http_json_message(monkeypatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "s3cret")

    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url,
            404,
            "Not Found",
            hdrs=None,
            fp=BytesIO(json.dumps({"message": "Not Found"}).encode()),
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    ok, payload, err = github_request("GET", "/repos/missing/nope")
    assert not ok and payload is None
    assert err == "HTTP 404: Not Found"


def _headers(fields: dict[str, str]):
    from email.message import Message

    message = Message()
    for key, value in fields.items():
        message[key] = value
    return message


class _HeaderResponse:
    def __init__(self, raw: bytes, headers) -> None:
        self._raw = raw
        self.headers = headers

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_HeaderResponse":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def test_github_request_sends_if_none_match_and_keeps_the_etag(monkeypatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "s3cret")
    captured: dict[str, str] = {}

    def fake_urlopen(request, timeout=None):
        headers = {key.lower(): value for key, value in request.header_items()}
        captured["match"] = headers.get("if-none-match", "")
        return _HeaderResponse(
            b'{"id": 1}',
            _headers({"ETag": 'W/"abc"', "X-RateLimit-Remaining": "4999"}),
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = github_request(
        "GET", "/repos/acme/widgets", if_none_match='W/"abc"'
    )
    ok, payload, err = result
    assert ok and err == ""
    assert payload == {"id": 1}
    assert captured["match"] == 'W/"abc"'
    assert result.etag == 'W/"abc"'
    assert result.remaining == 4999
    assert result.not_modified is False
    assert result.rate_limited is False


def test_conditional_304_is_success_and_does_not_look_like_a_failure(monkeypatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "s3cret")

    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url,
            304,
            "Not Modified",
            hdrs=_headers(
                {
                    "ETag": 'W/"abc"',
                    "X-RateLimit-Remaining": "5000",
                    "X-RateLimit-Reset": "1700000000",
                }
            ),
            fp=BytesIO(b""),
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = check_repo("acme", "widgets", if_none_match='W/"abc"')
    assert result == (True, "")
    assert result.not_modified is True
    assert result.etag == 'W/"abc"'
    assert result.remaining == 5000
    assert result.reset_at == 1700000000
    assert result.rate_limited is False


def test_rate_limited_403_is_not_a_missing_repo(monkeypatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "s3cret")
    body = {
        "message": (
            "API rate limit exceeded for user ID 1. "
            "If you reach out to GitHub Support for help, please include the request ID ABCD."
        )
    }

    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url,
            403,
            "Forbidden",
            hdrs=_headers(
                {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1700003600"}
            ),
            fp=BytesIO(json.dumps(body).encode()),
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = check_repo("acme", "widgets")
    assert result == (False, "HTTP 403: Rate limit exceeded")
    assert result.rate_limited is True
    assert result.remaining == 0
    assert result.reset_at == 1700003600


def test_forbidden_with_budget_left_is_not_a_rate_limit(monkeypatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "s3cret")

    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url,
            403,
            "Forbidden",
            hdrs=_headers({"X-RateLimit-Remaining": "4000"}),
            fp=BytesIO(
                json.dumps({"message": "Resource not accessible by integration"}).encode()
            ),
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = github_request("GET", "/repos/acme/widgets")
    ok, payload, err = result
    assert not ok and payload is None
    assert err == "HTTP 403: Resource not accessible by integration"
    assert result.rate_limited is False
    assert result.remaining == 4000


def test_list_labeled_issues_uses_one_rest_list() -> None:
    gh = FakeGh()
    gh.add_issue(41, "first", "Do the thing.")
    gh.add_issue(42, "second", "Also this.", labels=("docs",))
    ok, issues, err = list_labeled_issues("acme", "widgets", "agent-ready", api=gh)
    assert ok and not err
    assert [issue.number for issue in issues] == [41]
    assert issues[0].body == "Do the thing."
    assert gh.issue_lists == 1
    method, path, query, _body = gh.calls[-1]
    assert method == "GET"
    assert path == "/repos/acme/widgets/issues"
    assert query["labels"] == "agent-ready"
    assert query["state"] == "open"


def test_list_labeled_issues_drops_pull_requests() -> None:
    def api(method, path, *, query=None, body=None):
        _ = method, path, query, body
        return (
            True,
            [
                {
                    "number": 7,
                    "title": "a pr",
                    "body": "",
                    "pull_request": {"url": "https://api.github.com/repos/acme/widgets/pulls/7"},
                },
                {"number": 8, "title": "an issue", "body": "fix it"},
            ],
            "",
        )

    ok, issues, err = list_labeled_issues("acme", "widgets", "agent-ready", api=api)
    assert ok and not err
    assert [issue.number for issue in issues] == [8]


def test_parse_github_repo_matches_the_clone_parser() -> None:
    from samdesk_contracts.human_gate import parse_github_repo
    from samdesk_contracts.repo import parse_github_clone_url

    https = "https://github.com/acme/widgets.git"
    ssh = "git@github.com:acme/widgets.git"
    assert parse_github_repo(https) == parse_github_clone_url(https) == ("acme", "widgets")
    assert parse_github_repo(ssh) == parse_github_clone_url(ssh) == ("acme", "widgets")
    for text in ("http://github.com/acme/widgets", "github.com/acme/widgets", ""):
        assert parse_github_repo(text) is None
        assert parse_github_clone_url(text) is None


def test_a_full_page_past_the_limit_is_not_success() -> None:
    def api(method, path, *, query=None, body=None):
        _ = method, path, body
        page = int((query or {}).get("page") or 1)
        if page == 1:
            return True, [{"number": n, "title": str(n), "body": ""} for n in range(1, 101)], ""
        return True, [{"number": 101, "title": "101", "body": "more"}], ""

    ok, issues, err = list_labeled_issues(
        "acme", "widgets", "agent-ready", api=api, limit=100
    )
    assert not ok
    assert issues == []
    assert "100" in err


def test_a_list_that_ends_on_the_limit_is_complete() -> None:
    def api(method, path, *, query=None, body=None):
        _ = method, path, body
        page = int((query or {}).get("page") or 1)
        per_page = int((query or {}).get("per_page") or 100)
        start = (page - 1) * per_page
        rows = [
            {"number": n, "title": str(n), "body": ""}
            for n in range(start + 1, start + per_page + 1)
            if n <= 100
        ]
        return True, rows, ""

    ok, issues, err = list_labeled_issues(
        "acme", "widgets", "agent-ready", api=api, limit=100
    )
    assert ok and not err
    assert len(issues) == 100
    assert issues[-1].number == 100


def test_list_labeled_issues_walks_pages() -> None:
    def api(method, path, *, query=None, body=None):
        _ = method, path, body
        page = int((query or {}).get("page") or 1)
        if page == 1:
            return True, [{"number": n, "title": str(n), "body": ""} for n in range(1, 101)], ""
        if page == 2:
            return True, [{"number": 101, "title": "101", "body": "last"}], ""
        return True, [], ""

    ok, issues, err = list_labeled_issues(
        "acme", "widgets", "agent-ready", api=api, limit=101
    )
    assert ok and not err
    assert len(issues) == 101
    assert issues[-1].number == 101
    assert issues[-1].body == "last"


def test_check_repo_and_labels_are_rest_gets() -> None:
    gh = FakeGh()
    gh.labels = ["agent-ready", "docs"]
    ok, err = check_repo("acme", "widgets", api=gh)
    assert ok and not err
    ok, labels, err = list_repo_labels("acme", "widgets", api=gh)
    assert ok and not err
    assert labels == ["agent-ready", "docs"]
    assert gh.repo_views == 1
    assert gh.label_lists == 1


def test_list_branches_reads_names_and_honors_a_304() -> None:
    gh = FakeGh()
    gh.branches = ["dev", "main"]
    ok, names, err = list_branches("acme", "widgets", api=gh)
    assert (ok, names, err) == (True, ["dev", "main"], "")
    assert gh.branch_lists == 1

    def api(method, path, *, query=None, body=None, if_none_match=""):
        _ = method, query, body
        assert path == "/repos/acme/widgets/branches"
        if if_none_match:
            return GitHubResult((True, None, ""), not_modified=True, etag=if_none_match)
        return GitHubResult((True, [{"name": "main"}], ""), etag='W/"b"')

    ok, names, err = list_branches("acme", "widgets", api=api)
    assert (ok, names, err) == (True, ["main"], "")
    ok, names, err = list_branches("acme", "widgets", api=api, if_none_match='W/"b"')
    assert ok and names is None and err == ""

    wide = FakeGh()
    wide.branches = [f"b{n}" for n in range(101)]
    ok, names, err = list_branches("acme", "widgets", api=wide, limit=100)
    assert not ok and names is None and "exceeded" in err


def test_list_merge_prs_reads_github_mergeable() -> None:
    gh = FakeGh()
    gh.add_merge_success(12, "clean", "https://github.com/acme/widgets/pull/12", branch="ok")
    gh.add_merge_fail(13, "stuck", "https://github.com/acme/widgets/pull/13", branch="nope")
    ok, success, err = list_merge_prs("acme", "widgets", MERGE_CHECK_SUCCESS, api=gh)
    assert ok and not err
    assert [pr.number for pr in success] == [12]
    assert success[0].branch == "ok"
    ok, failed, err = list_merge_prs("acme", "widgets", MERGE_CHECK_FAILURE, api=gh)
    assert ok and not err
    assert [pr.number for pr in failed] == [13]
    assert any(
        method == "GET" and path.endswith("/pulls")
        for method, path, _query, _body in gh.calls
    )
    assert any(
        method == "GET" and path.endswith("/pulls/12")
        for method, path, _query, _body in gh.calls
    )
    assert not any(
        method == "GET" and path.endswith("/check-runs")
        for method, path, _query, _body in gh.calls
    )


def _pull_list_queries(gh: FakeGh) -> list[dict]:
    return [
        query
        for method, path, query, _body in gh.calls
        if method == "GET" and path.endswith("/pulls")
    ]


def test_merge_resolver_ignores_an_issue_target() -> None:
    """``#N`` and an issue URL are not a base. A branch name is."""
    from merge_resolver_app import _branch_base

    url = "https://github.com/acme/widgets/issues/15"
    assert _branch_base(None) == ("", "")
    assert _branch_base("  ") == ("", "")
    assert _branch_base("main") == ("main", "")
    assert _branch_base("feature/issues/41") == ("feature/issues/41", "")
    assert _branch_base("#15") == ("", "#15 is an issue, not a branch")
    assert _branch_base(url) == ("", f"{url} is an issue, not a branch")


def test_list_merge_prs_defaults_to_dev_and_none_lists_every_base() -> None:
    """Omitting ``base`` still filters to ``dev``. ``None`` does not filter."""
    gh = FakeGh()
    gh.add_merge_fail(15, "ark", base="main", branch="fix-ark")
    gh.add_merge_fail(16, "desk", base="dev", branch="fix-desk")

    ok, failed, err = list_merge_prs("acme", "widgets", MERGE_CHECK_FAILURE, api=gh)
    assert ok and not err
    assert [pr.number for pr in failed] == [16]
    assert _pull_list_queries(gh)[-1]["base"] == "dev"

    ok, failed, err = list_merge_prs(
        "acme", "widgets", MERGE_CHECK_FAILURE, api=gh, base="main"
    )
    assert ok and not err
    assert [pr.number for pr in failed] == [15]
    assert _pull_list_queries(gh)[-1]["base"] == "main"

    ok, failed, err = list_merge_prs(
        "acme", "widgets", MERGE_CHECK_FAILURE, api=gh, base=None
    )
    assert ok and not err
    assert [pr.number for pr in failed] == [15, 16]
    assert "base" not in _pull_list_queries(gh)[-1]


def test_list_open_prs_keeps_every_open_pull() -> None:
    """Open pulls stay on the board whether or not GitHub has scored them."""

    def api(method, path, *, query=None, body=None):
        _ = method, body
        assert path == "/repos/acme/widgets/pulls"
        assert (query or {}).get("state") == "open"
        assert "base" not in (query or {})
        return (
            True,
            [
                {
                    "number": 12,
                    "title": "clean",
                    "html_url": "https://github.com/acme/widgets/pull/12",
                    "head": {"ref": "feature"},
                    "base": {"ref": "dev"},
                    "mergeable": True,
                },
                {
                    "number": 13,
                    "title": "stuck",
                    "html_url": "https://github.com/acme/widgets/pull/13",
                    "head": {"ref": "nope"},
                    "base": {"ref": "main"},
                    "mergeable": False,
                },
                {
                    "number": 14,
                    "title": "",
                    "head": {"ref": "wip"},
                    "base": {"ref": "dev"},
                    "mergeable": None,
                },
            ],
            "",
        )

    ok, prs, err = list_open_prs("acme", "widgets", api=api)
    assert ok and not err
    assert [(pr.number, pr.title, pr.branch, pr.base) for pr in prs] == [
        (12, "clean", "feature", "dev"),
        (13, "stuck", "nope", "main"),
        (14, "PR #14", "wip", "dev"),
    ]
    assert prs[2].url == "https://github.com/acme/widgets/pull/14"
    assert [pr.mergeable for pr in prs] == [True, False, None]


def test_list_open_prs_resolves_mergeable_and_honors_a_304() -> None:
    """Scoring reads each pull. A 304 keeps the caller's list and does not score."""
    gh = FakeGh()
    gh.add_pull_request(1, head="green-b", mergeable=True)
    gh.add_pull_request(2, head="red-b", mergeable=False)
    gh.add_pull_request(3, head="pending-b", mergeable=None)
    ok, prs, err = list_open_prs("acme", "widgets", api=gh, resolve_mergeable=True)
    assert ok and not err
    assert [(pr.branch, pr.mergeable) for pr in prs] == [
        ("green-b", True),
        ("red-b", False),
        ("pending-b", None),
    ]
    assert any(path.endswith("/pulls/1") for _method, path, _query, _body in gh.calls)

    def api(method, path, *, query=None, body=None, if_none_match=""):
        _ = method, query, body
        if path.endswith("/pulls"):
            if if_none_match:
                return GitHubResult((True, None, ""), not_modified=True, etag=if_none_match)
            return GitHubResult(
                (
                    True,
                    [
                        {
                            "number": 9,
                            "title": "scored",
                            "head": {"ref": "topic"},
                            "base": {"ref": "dev"},
                        }
                    ],
                    "",
                ),
                etag='W/"p"',
            )
        return GitHubResult((True, {"number": 9, "mergeable": True}, ""))

    ok, scored, err = list_open_prs(
        "acme", "widgets", api=api, resolve_mergeable=True
    )
    assert ok and not err
    assert scored is not None and [(pr.branch, pr.mergeable) for pr in scored] == [
        ("topic", True)
    ]
    ok, fresh, err = list_open_prs(
        "acme", "widgets", api=api, if_none_match='W/"p"', resolve_mergeable=True
    )
    assert ok and fresh is None and not err


def test_list_merge_prs_uses_native_mergeable_on_each_pull() -> None:
    """The list endpoint omits mergeable; each open pull is fetched once."""
    gh = FakeGh()
    gh.add_pull_request(176, title="faq", mergeable=True, head="cursor/faq")
    gh.add_pull_request(175, title="help", mergeable=False, head="cursor/help")
    ok, success, err = list_merge_prs("acme", "widgets", MERGE_CHECK_SUCCESS, api=gh)
    assert ok and not err
    assert [pr.number for pr in success] == [176]
    assert success[0].branch == "cursor/faq"
    ok, failed, err = list_merge_prs("acme", "widgets", MERGE_CHECK_FAILURE, api=gh)
    assert ok and not err
    assert [pr.number for pr in failed] == [175]
    assert any(
        method == "GET" and path.endswith("/pulls/176")
        for method, path, _query, _body in gh.calls
    )


def test_list_merge_prs_records_unscored_pulls_and_omits_them() -> None:
    """Null mergeable is not success and not failure."""
    gh = FakeGh()
    gh.add_pull_request(12, title="pending", mergeable=None, head="cursor/pending")
    gh.add_pull_request(13, title="stuck", mergeable=False, head="cursor/stuck")
    unscored: list[int] = []
    ok, success, err = list_merge_prs(
        "acme", "widgets", MERGE_CHECK_SUCCESS, api=gh, unscored=unscored
    )
    assert ok and not err
    assert success == []
    assert unscored == [12]
    failed_unscored: list[int] = []
    ok, failed, err = list_merge_prs(
        "acme", "widgets", MERGE_CHECK_FAILURE, api=gh, unscored=failed_unscored
    )
    assert ok and not err
    assert [pr.number for pr in failed] == [13]
    assert failed_unscored == [12]


def test_list_merge_prs_fails_when_a_pull_cannot_be_read() -> None:
    """A rate limit must not look like an empty, healthy queue."""
    gh = FakeGh()
    gh.add_merge_success(12, "clean", branch="ok")
    gh.add_merge_fail(13, "stuck", branch="nope")
    gh.pull_view_errors[13] = "HTTP 403: rate limit exceeded"
    unscored: list[int] = []
    ok, success, err = list_merge_prs(
        "acme", "widgets", MERGE_CHECK_SUCCESS, api=gh, unscored=unscored
    )
    assert not ok
    assert success == []
    assert unscored == []
    assert "403" in err


def test_list_merge_prs_treats_a_missing_pull_as_gone() -> None:
    gh = FakeGh()
    gh.add_merge_success(12, "clean", branch="ok")
    gh.add_merge_fail(13, "stuck", branch="nope")
    gh.pull_view_errors[13] = "HTTP 404: Not Found"
    unscored: list[int] = []
    ok, success, err = list_merge_prs(
        "acme", "widgets", MERGE_CHECK_SUCCESS, api=gh, unscored=unscored
    )
    assert ok and not err
    assert [pr.number for pr in success] == [12]
    assert unscored == []
    ok, failed, err = list_merge_prs(
        "acme", "widgets", MERGE_CHECK_FAILURE, api=gh
    )
    assert ok and not err
    assert failed == []


_ASSET = "08d5d85a-b329-47c0-b725-f90ab78835e6"
_ATTACHMENT = f"https://github.com/user-attachments/assets/{_ASSET}"
_SIGNED = (
    "https://private-user-images.githubusercontent.com/1/"
    f"{_ASSET}.png?jwt=abc&sig=def"
)


def test_resolve_issue_pictures_inlines_private_attachment() -> None:
    from samdesk_contracts.human_gate import resolve_issue_pictures

    html = (
        '<p><img src="https://private-user-images.githubusercontent.com/1/'
        f'{_ASSET}.png?jwt=abc&amp;sig=def" alt="Image"></p>'
    )
    seen: dict[str, str] = {}

    def api(method, path, **kwargs):
        seen["accept"] = kwargs.get("accept", "")
        seen["path"] = path
        return True, {"body_html": html}, ""

    def download(url):
        seen["download"] = url
        return b"\x89PNG\r\n\x1a\n", "image/png"

    images, dropped = resolve_issue_pictures(
        [_ATTACHMENT, "https://example.com/plain.png"],
        repo_url="https://github.com/acme/widgets",
        issue="145",
        api=api,
        download=download,
    )
    assert dropped == []
    assert seen["accept"] == "application/vnd.github.html+json"
    assert seen["path"].endswith("/issues/145")
    assert seen["download"] == _SIGNED
    assert images[0].data.startswith(b"\x89PNG")
    assert images[0].mime_type == "image/png"
    assert images[0].url == ""
    assert images[1].url == "https://example.com/plain.png"
    assert images[1].data == b""


def test_resolve_issue_pictures_keeps_a_public_attachment_url() -> None:
    from samdesk_contracts.human_gate import resolve_issue_pictures

    html = f'<img src="{_ATTACHMENT}">'

    def api(method, path, **kwargs):
        return True, {"body_html": html}, ""

    def download(url):
        raise AssertionError(url)

    images, dropped = resolve_issue_pictures(
        [_ATTACHMENT],
        repo_url="https://github.com/acme/widgets",
        issue="#145",
        api=api,
        download=download,
    )
    assert dropped == []
    assert images[0].url == _ATTACHMENT
    assert images[0].data == b""


def test_resolve_issue_pictures_drops_a_private_url_it_cannot_fetch() -> None:
    from samdesk_contracts.human_gate import resolve_issue_pictures

    def api(method, path, **kwargs):
        return False, None, "HTTP 404: Not Found"

    images, dropped = resolve_issue_pictures(
        [_ATTACHMENT, "https://example.com/plain.png"],
        repo_url="https://github.com/acme/widgets",
        issue="145",
        api=api,
        download=lambda url: (_ for _ in ()).throw(AssertionError(url)),
    )
    assert len(images) == 1
    assert images[0].url == "https://example.com/plain.png"
    assert images[0].data == b""
    assert dropped == [_ATTACHMENT]


def test_download_image_refuses_the_web_attachment_url() -> None:
    import pytest
    from samdesk_contracts.human_gate import download_image

    with pytest.raises(ValueError, match="refusing"):
        download_image(_ATTACHMENT)


def test_download_image_does_not_send_the_github_token(monkeypatch) -> None:
    from samdesk_contracts.human_gate import download_image

    monkeypatch.setenv("GH_TOKEN", "s3cret")
    captured: dict[str, str] = {}

    class _Response:
        headers = {"Content-Type": "image/png", "Content-Length": "8"}

        def read(self, _n):
            return b"\x89PNG\r\n\x1a\n"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return None

    def fake_urlopen(request, timeout=None):
        headers = {key.lower(): value for key, value in request.header_items()}
        captured["url"] = request.full_url
        captured["auth"] = headers.get("authorization", "")
        return _Response()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    data, mime = download_image(_SIGNED)
    assert data.startswith(b"\x89PNG")
    assert mime == "image/png"
    assert captured["auth"] == ""
    assert captured["url"].startswith("https://private-user-images.githubusercontent.com/")


def test_closing_keywords_match_case_and_ignore_urls() -> None:
    from samdesk_contracts.human_gate import closing_issue_numbers

    body = "\n".join(
        [
            "See https://github.com/acme/widgets/issues/155",
            "and https://example.com/notes#99",
            "Closes #41, FIXES #42",
            "resolves #43",
            "CLOSED #44",
            "fixing #8 should not count",
            "prefix #7 should not count",
            "Closes #41",
            "Closes https://github.com/acme/widgets/issues/12",
        ]
    )
    assert closing_issue_numbers(body) == [41, 42, 43, 44]


def test_an_unmerged_pull_touches_nothing_and_a_merge_closes_the_issue() -> None:
    from samdesk_contracts.human_gate import apply_pull_lifecycle

    gh = FakeGh()
    gh.add_issue(7, "ticket")
    closed = apply_pull_lifecycle(
        "acme", "widgets", "Needs another pass.\n\nCloses #7\n", merged=False, api=gh
    )
    assert closed == 0
    assert gh.calls == []
    assert gh.issues[0].state == "open"
    assert gh.issues[0].labels == ("agent-ready",)
    assert gh.comments == {}

    closed = apply_pull_lifecycle(
        "acme", "widgets", "Closes #7\n", merged=True, commit="abc1234", api=gh
    )
    assert closed == 1
    assert gh.issue_closes == 1
    assert gh.issues[0].state == "closed"
    assert gh.issues[0].state_reason == "completed"
    assert gh.comments[7][-1] == "Closed in abc1234"
    # Closing is the only write. Labels are a person's.
    assert not any("/labels" in path for _method, path, _query, _body in gh.calls)


def test_link_pr_appends_closes_once() -> None:
    from samdesk_contracts.human_gate import link_pr_to_issue

    gh = FakeGh()
    gh.add_pull_request(3, body="Did the work.")
    ok, err = link_pr_to_issue("acme", "widgets", 3, 41, api=gh)
    assert ok and not err
    assert gh.pull_requests[0].body.endswith("Closes #41\n")
    assert "Did the work." in gh.pull_requests[0].body
    ok, err = link_pr_to_issue("acme", "widgets", 3, 41, api=gh)
    assert ok and not err
    assert gh.pull_requests[0].body.count("Closes #41") == 1


def test_the_lifecycle_script_fails_loudly_when_an_issue_cannot_be_closed(
    monkeypatch, capsys
) -> None:
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "issue_lifecycle_script",
        Path(__file__).resolve().parents[1] / "tools" / "scripts" / "issue_lifecycle.py",
    )
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)

    monkeypatch.setenv("GITHUB_REPOSITORY", "acme/widgets")
    monkeypatch.setenv("PR_MERGED", "true")
    monkeypatch.setenv("PR_BODY", "Closes #7")
    monkeypatch.setattr(script, "apply_pull_lifecycle", lambda *a, **k: 0)
    assert script.main() == 1
    assert "could not be closed" in capsys.readouterr().err

    monkeypatch.setattr(script, "apply_pull_lifecycle", lambda *a, **k: 1)
    assert script.main() == 0

    monkeypatch.setenv("PR_MERGED", "false")
    monkeypatch.setattr(script, "apply_pull_lifecycle", lambda *a, **k: 0)
    assert script.main() == 0


def test_issue_lifecycle_workflow_checks_out_the_base_only() -> None:
    from pathlib import Path

    text = Path(".github/workflows/issue-lifecycle.yml").read_text()
    # pull_request_target would run main's copy of this file, not dev's.
    assert "  pull_request:" in text
    assert "pull_request_target:" not in text
    assert "contents: read" in text
    assert "issues: write" in text
    assert "pull-requests: read" in text
    assert "github.event.pull_request.head" not in text
    assert "github.event.pull_request.base.ref" in text
    assert "persist-credentials: false" in text


def test_issue_lifecycle_workflow_installs_what_the_script_imports() -> None:
    """samdesk_contracts/__init__ imports redis, so the runner must install it.

    Importing worked on a bare runner only because source/contracts/redis/ (a
    docs folder) shadows the real package as a namespace package.
    """
    import re
    from pathlib import Path

    text = Path(".github/workflows/issue-lifecycle.yml").read_text()
    setup = text.index("actions/setup-python@")
    install = re.search(r"pip install[^\n]*redis", text)
    script = text.index("tools/scripts/issue_lifecycle.py")
    assert install is not None
    assert text.index("python-version", setup) < install.start() < script
    assert '"3.13"' in text[setup:install.start()]
    assert text.index("actions/checkout@") < setup
    assert "python3 tools" not in text  # the setup-python interpreter is `python`


def test_requirements_the_workflow_installs_cover_the_contract_package_imports() -> None:
    """Every third-party import of the package __init__ chain is installable by pip install redis."""
    import ast
    import sys
    from pathlib import Path

    root = Path("source/contracts/samdesk_contracts")
    stdlib = set(sys.stdlib_module_names)
    third_party: set[str] = set()
    # Only what `import samdesk_contracts.human_gate` loads at import time.
    for name in ("__init__", "supervisor_client", "human_gate", "secrets"):
        tree = ast.parse((root / f"{name}.py").read_text(encoding="utf-8"))
        for node in tree.body:
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module.split(".")[0]]
            third_party |= {n for n in names if n not in stdlib and n != "samdesk_contracts"}
    assert third_party <= {"redis"}, third_party


def test_a_connection_that_dies_mid_read_is_a_failed_result_not_an_exception(monkeypatch) -> None:
    import http.client

    monkeypatch.setenv("GH_TOKEN", "s3cret")

    class Broken:
        def __init__(self, exc: BaseException) -> None:
            self._exc = exc

        def read(self) -> bytes:
            raise self._exc

        def __enter__(self) -> "Broken":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    failures = [
        ConnectionResetError("connection reset by peer"),
        http.client.IncompleteRead(b"abc", 10),
        http.client.RemoteDisconnected("closed"),
        ConnectionAbortedError("aborted"),
    ]
    for failure in failures:
        monkeypatch.setattr(urllib.request, "urlopen", lambda *a, _f=failure, **k: Broken(_f))
        result = github_request("GET", "/repos/acme/widgets")
        ok, payload, err = result
        assert (ok, payload) == (False, None)
        assert err.startswith("GitHub request failed:")
        assert not result.not_modified and not result.rate_limited


def test_a_body_that_is_not_utf8_is_a_failed_result(monkeypatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "s3cret")
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda *a, **k: _HttpResponse(b"\xff\xfe not utf-8")
    )
    ok, payload, err = github_request("GET", "/repos/acme/widgets")
    assert (ok, payload) == (False, None)
    assert err.startswith("Invalid GitHub response:")


def test_a_malformed_url_is_a_failed_result(monkeypatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "s3cret")

    def refuse(*args, **kwargs):
        raise ValueError("unknown url type: 'repos/acme'")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    ok, payload, err = github_request("GET", "/repos/acme/widgets")
    assert (ok, payload) == (False, None)
    assert "unknown url type" in err


def _list_api(total: int):
    """A GitHub list endpoint with ``total`` rows, ``per_page``-aware."""
    calls: list[tuple[int, int]] = []

    def api(method, path, *, query=None, body=None):
        per_page = int(query["per_page"])
        page = int(query["page"])
        calls.append((page, per_page))
        start = (page - 1) * per_page
        rows = [{"n": i} for i in range(start, min(start + per_page, total))]
        return True, rows, ""

    return api, calls


def test_get_pages_agrees_with_its_docstring_for_a_limit_that_is_not_a_page_multiple() -> None:
    from samdesk_contracts.human_gate import _get_pages

    # limit 150 with 100-row pages: at most 150 rows is ok and complete,
    # more than 150 is an error, whichever page the surplus lands on.
    for total in (0, 1, 99, 100, 149, 150):
        api, _ = _list_api(total)
        ok, rows, err = _get_pages(api, "/x", {}, 150)
        assert ok, (total, err)
        assert len(rows) == total
    for total in (151, 160, 199, 200, 250):
        api, _ = _list_api(total)
        ok, rows, err = _get_pages(api, "/x", {}, 150)
        assert (ok, rows) == (False, []), total
        assert "exceeded 150" in err


def test_get_pages_with_a_page_sized_limit_still_probes_for_more() -> None:
    from samdesk_contracts.human_gate import _get_pages

    for total, expected_ok in ((100, True), (101, False)):
        api, calls = _list_api(total)
        ok, rows, _ = _get_pages(api, "/x", {}, 100)
        assert ok is expected_ok
        assert calls[-1][0] == 2  # the second page was asked for
        if ok:
            assert len(rows) == 100


def test_get_pages_small_limit_uses_a_small_page() -> None:
    from samdesk_contracts.human_gate import _get_pages

    api, calls = _list_api(5)
    assert _get_pages(api, "/x", {}, 3)[0] is False
    api, calls = _list_api(3)
    ok, rows, _ = _get_pages(api, "/x", {}, 3)
    assert ok and len(rows) == 3
    assert _get_pages(api, "/x", {}, 0) == (True, [], "")