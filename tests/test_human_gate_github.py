"""Human-gate GitHub reads go through REST, not the ``gh`` CLI."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from io import BytesIO

from megadesk_contracts.human_gate import (
    GITHUB_API_URL,
    LABEL_AGENT_READY,
    LABEL_IN_PROGRESS,
    MERGE_CHECK_FAILURE,
    MERGE_CHECK_SUCCESS,
    check_repo,
    github_request,
    list_labeled_issues,
    list_merge_prs,
    list_repo_labels,
    relabel_issue,
)
from megadesk_contracts.testing import FakeGh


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


def test_relabel_issue_uses_rest_label_routes() -> None:
    gh = FakeGh()
    gh.add_issue(41, "x")
    ok, err = relabel_issue("acme", "widgets", 41, api=gh)
    assert ok and not err
    assert LABEL_IN_PROGRESS in gh.issues[0].labels
    assert LABEL_AGENT_READY not in gh.issues[0].labels
    methods_paths = [(method, path) for method, path, _query, _body in gh.calls]
    assert ("POST", "/repos/acme/widgets/labels") in methods_paths
    assert ("POST", "/repos/acme/widgets/issues/41/labels") in methods_paths
    assert (
        "DELETE",
        "/repos/acme/widgets/issues/41/labels/agent-ready",
    ) in methods_paths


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
    from megadesk_contracts.human_gate import resolve_issue_pictures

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
    from megadesk_contracts.human_gate import resolve_issue_pictures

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
    from megadesk_contracts.human_gate import resolve_issue_pictures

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
    from megadesk_contracts.human_gate import download_image

    with pytest.raises(ValueError, match="refusing"):
        download_image(_ATTACHMENT)


def test_download_image_does_not_send_the_github_token(monkeypatch) -> None:
    from megadesk_contracts.human_gate import download_image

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
