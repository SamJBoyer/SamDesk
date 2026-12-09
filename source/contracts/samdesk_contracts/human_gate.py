"""What every human gate reads off GitHub, defined once.

A **human gate** is a node where a person decides that a step may proceed:
Issue Selector hands an agent-ready ticket to a factory, and Merge Resolver sends an
agent at a pull request that stopped merging. Branch Selector lists branches
(``list_branches``) and open pulls (``list_open_prs``). What pressing the
button means is different enough that these are separate nodes with separate
wiring — see ``nodes/IssueSelector``, ``nodes/MergeResolver``, and
``nodes/BranchSelector``. Issue Selector still reads issue labels.
Merge Resolver reads GitHub's own ``mergeable`` field on
each open pull request and keeps the ones GitHub marks ``false``. GitHub calculates
that field whenever the head or the base moves, so this repo does not post a
merge check of its own. The list endpoint leaves ``mergeable`` null;
``list_merge_prs`` reads it from ``GET /pulls/{number}``. A pull GitHub has not
scored yet stays off the queue. Callers that pass ``unscored`` learn those
numbers: null is not the same as leaving the queue. A failed read is an error,
not an empty queue.

Reads go through GitHub's REST API (``github_request``), not the ``gh`` CLI:
one HTTP call lists a page of issues with bodies, which is what the
Issue Selector poll needs. ``api`` is injected so a caller (or the integration
suite) can swap ``github_request`` for a stand-in; looking it up at call time
means patching ``samdesk_contracts.human_gate.github_request`` is enough.

The only label this repo reads is ``agent-ready``, and only a person writes
it. Nothing here writes labels: where a run stands lives in Redis (``WORK``,
``CLOUDRUN``, ``CLOUDFINISHED``), not on the issue. Merges into ``dev`` do
not close issues by themselves — GitHub only honors ``Closes #N`` on the
default branch — so ``apply_pull_lifecycle`` does that from the workflow.
"""

from __future__ import annotations

import html
import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import urlparse

from samdesk_contracts.secrets import get_secret
from samdesk_contracts.wire.factory import DEFAULT_STARTING_REF

GH_TIMEOUT_SEC = 15
ISSUE_LIST_LIMIT = 100
GITHUB_API_URL = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"
GITHUB_PER_PAGE = 100

# Applied by a person. It is the dispatcher's default queue.
LABEL_AGENT_READY = "agent-ready"

# ``Closes #N`` and the other GitHub closing keywords. ``dev`` is not the
# default branch, so this pattern is what the workflow acts on. A ``#N``
# inside a URL is not a keyword.
_CLOSING_REF = re.compile(
    r"(?<![A-Za-z0-9])(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)\b",
    re.IGNORECASE,
)
_URL = re.compile(r"https?://[^\s)>\]]+")

# Verdicts ``list_merge_prs`` filters on. They mirror GitHub's ``mergeable``
# boolean: ``true`` is success, ``false`` is failure.
MERGE_CHECK_SUCCESS = "success"
MERGE_CHECK_FAILURE = "failure"

# GitHub issue bodies carry screenshots as markdown images or <img src>.
_MD_IMAGE = re.compile(r"!\[(?:[^\]]*)\]\((https?://[^)\s]+)\)")
_HTML_IMAGE = re.compile(
    r"<img\b[^>]*\bsrc=['\"](https?://[^'\"]+)['\"]",
    re.IGNORECASE,
)
# Private-repo screenshots. The web URL 404s without a browser session;
# the HTML issue body rewrites it onto this host with a short-lived JWT.
_USER_ATTACHMENT = re.compile(
    r"^https?://(?:www\.)?github\.com/user-attachments/assets/"
    r"([A-Za-z0-9-]+)(?:[/?].*)?$",
    re.IGNORECASE,
)
_PRIVATE_IMAGE_HOST = "private-user-images.githubusercontent.com"
ISSUE_HTML_ACCEPT = "application/vnd.github.html+json"
MAX_PROMPT_IMAGE_BYTES = 8 * 1024 * 1024

GitHubRequest = Callable[..., tuple[bool, Any, str]]

__all__ = [
    "DEFAULT_STARTING_REF",
    "GITHUB_API_URL",
    "GITHUB_API_VERSION",
    "GH_TIMEOUT_SEC",
    "GateIssue",
    "GatePullRequest",
    "ISSUE_LIST_LIMIT",
    "LABEL_AGENT_READY",
    "MERGE_CHECK_FAILURE",
    "MERGE_CHECK_SUCCESS",
    "apply_pull_lifecycle",
    "check_repo",
    "IssuePicture",
    "closing_issue_numbers",
    "close_completed_issue",
    "extract_issue_pictures",
    "github_issue_kind",
    "GitHubResult",
    "github_request",
    "link_pr_to_issue",
    "list_branches",
    "list_labeled_issues",
    "list_merge_prs",
    "list_open_prs",
    "list_repo_labels",
    "normalize_repo_url",
    "parse_github_repo",
    "resolve_github_token",
    "resolve_issue_pictures",
]


@dataclass(frozen=True)
class IssuePicture:
    """One screenshot safe to attach to an agent prompt.

    ``url`` is a picture Cursor can fetch itself. ``data`` is bytes we already
    downloaded, for a private GitHub attachment whose web URL returns 404.
    """

    url: str = ""
    data: bytes = b""
    mime_type: str = ""


@dataclass
class GateIssue:
    """One open issue carrying the label a gate targets."""

    number: int
    title: str
    body: str = ""
    url: str = ""


@dataclass
class GatePullRequest:
    """One open pull request: number, title, url, head branch, and base.

    ``mergeable`` is GitHub's flag when the payload carried it: True, False,
    or None while GitHub is still scoring or the field was absent.
    """

    number: int
    title: str
    url: str
    branch: str
    base: str
    mergeable: Optional[bool] = None


def resolve_github_token() -> str:
    """``GH_TOKEN``, else ``GITHUB_TOKEN``. Empty means the REST client cannot auth."""
    return get_secret("GH_TOKEN")


class GitHubResult(tuple):
    """``(ok, payload, error)`` or ``(ok, error)`` plus rate-limit fields.

    ``github_request`` unpacks as three values, ``check_repo`` as two. Callers
    that only unpack keep working. ``not_modified`` is a conditional 304,
    which does not spend the token's primary rate limit. ``remaining`` is
    ``X-RateLimit-Remaining`` (``None`` when GitHub did not send it).
    ``reset_at`` is ``X-RateLimit-Reset`` in unix seconds. ``retry_after`` is
    a ``Retry-After`` delay in seconds. ``rate_limited`` is set when the
    status is 429, the body says rate limit, or a 403 reports remaining 0.
    """

    etag: str
    remaining: Optional[int]
    reset_at: Optional[int]
    retry_after: Optional[float]
    not_modified: bool
    rate_limited: bool

    def __new__(
        cls,
        values: tuple,
        *,
        etag: str = "",
        remaining: Optional[int] = None,
        reset_at: Optional[int] = None,
        retry_after: Optional[float] = None,
        not_modified: bool = False,
        rate_limited: bool = False,
    ) -> "GitHubResult":
        self = tuple.__new__(cls, values)
        self.etag = etag or ""
        self.remaining = remaining
        self.reset_at = reset_at
        self.retry_after = retry_after
        self.not_modified = bool(not_modified)
        self.rate_limited = bool(rate_limited)
        return self


def github_request(
    method: str,
    path: str,
    *,
    query: Optional[Mapping[str, Any]] = None,
    body: Any = None,
    accept: str = "",
    if_none_match: str = "",
) -> GitHubResult:
    """One GitHub REST call. ``(ok, parsed_json, error)``; never raises.

    ``path`` is the API path including the leading slash
    (``/repos/acme/widgets/issues``). ``parsed_json`` is ``None`` on empty
    bodies (204), on a conditional 304, and on failure.

    ``if_none_match`` is sent as ``If-None-Match``. A 304 is success with
    ``not_modified`` set and does not count against the primary rate limit.
    The result carries ``ETag`` and the rate-limit headers GitHub sent. A
    rate-limited 403 or 429 sets ``rate_limited`` and the error is
    ``HTTP <code>: Rate limit exceeded``.
    """
    token = resolve_github_token()
    if not token:
        return _github_result(False, None, "GH_TOKEN or GITHUB_TOKEN is not set")

    url = f"{GITHUB_API_URL}{path}"
    if query:
        encoded = urllib.parse.urlencode(
            {
                str(key): str(value)
                for key, value in query.items()
                if value is not None and value != ""
            }
        )
        if encoded:
            url = f"{url}?{encoded}"

    headers = {
        "Accept": (accept or "").strip() or "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "SamDesk",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
    }
    match = (if_none_match or "").strip()
    if match:
        headers["If-None-Match"] = match
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"

    request = urllib.request.Request(
        url, data=data, headers=headers, method=(method or "GET").upper()
    )
    try:
        with urllib.request.urlopen(request, timeout=GH_TIMEOUT_SEC) as response:
            raw = response.read().decode("utf-8")
            meta = _rate_meta(getattr(response, "headers", None))
    except urllib.error.HTTPError as exc:
        meta = _rate_meta(getattr(exc, "headers", None))
        if exc.code == 304:
            try:
                exc.read()
            except Exception:
                pass
            if not meta["etag"]:
                meta["etag"] = match
            meta["not_modified"] = True
            return _github_result(True, None, "", **meta)
        err = _github_http_error(exc)
        if _is_rate_limited(exc.code, err, meta["remaining"], meta["retry_after"]):
            meta["rate_limited"] = True
            err = f"HTTP {exc.code}: Rate limit exceeded"
        return _github_result(False, None, err, **meta)
    except urllib.error.URLError as exc:
        reason = exc.reason
        if _is_timeout(reason):
            return _github_result(False, None, "GitHub API timed out")
        return _github_result(False, None, str(reason or exc))
    except TimeoutError:
        return _github_result(False, None, "GitHub API timed out")
    except UnicodeDecodeError as exc:
        return _github_result(False, None, f"Invalid GitHub response: {exc}")
    except (OSError, http.client.HTTPException, ValueError) as exc:
        # A reset, a truncated body (IncompleteRead), a malformed URL: the
        # docstring promises this function does not raise.
        detail = str(exc) or type(exc).__name__
        return _github_result(False, None, f"GitHub request failed: {detail}")

    if not raw.strip():
        return _github_result(True, None, "", **meta)
    try:
        return _github_result(True, json.loads(raw), "", **meta)
    except json.JSONDecodeError as exc:
        return _github_result(False, None, f"Invalid GitHub JSON: {exc}", **meta)


def parse_github_repo(git_url: str) -> Optional[tuple[str, str]]:
    """``(owner, repo)`` for ``https://github.com`` or ``git@github.com``.

    Same rules as ``repo.parse_github_clone_url``. ``http://`` and a bare host
    are not a repository.
    """
    from samdesk_contracts.repo import parse_github_clone_url

    return parse_github_clone_url(git_url)


def normalize_repo_url(git_url: str, owner: str, repo: str) -> str:
    return f"https://github.com/{owner}/{repo}"


def extract_issue_pictures(body: str) -> list[str]:
    """Image URLs embedded in a GitHub issue body, in document order.

    Issue Selector puts these on the order so a factory can attach them as
    agent context. Markdown ``![alt](url)`` and HTML ``<img src>`` are the
    two forms GitHub actually writes when someone drops a screenshot on an
    issue; a bare URL in the text is not a picture.
    """
    text = body or ""
    found: list[tuple[int, str]] = []
    for match in _MD_IMAGE.finditer(text):
        found.append((match.start(), match.group(1)))
    for match in _HTML_IMAGE.finditer(text):
        found.append((match.start(), match.group(1)))
    seen: set[str] = set()
    out: list[str] = []
    for _pos, url in sorted(found, key=lambda item: item[0]):
        if url in seen:
            continue
        seen.add(url)
        out.append(url)
    return out


def resolve_issue_pictures(
    urls: Sequence[str],
    *,
    repo_url: str = "",
    issue: str = "",
    api: Optional[GitHubRequest] = None,
    download: Optional[Callable[[str], tuple[bytes, str]]] = None,
) -> tuple[list[IssuePicture], list[str]]:
    """Pictures Cursor can accept, and the URLs that were left off.

    A normal ``https`` URL is passed through. ``github.com/user-attachments``
    on a private repo 404s for Cursor's fetcher and for a token presented to
    that same URL — GitHub only serves it to a browser session. The issue's
    HTML body rewrites the image onto a short-lived signed
    ``private-user-images`` URL; those bytes are inlined. A private attachment
    we cannot download is omitted so ``agent.send`` is not rejected with
    ``Image URL returned status 404``.
    """
    fetcher = download or download_image
    ordered = [str(url).strip() for url in urls if str(url).strip()]
    classified = [(url, _attachment_asset_id(url)) for url in ordered]
    html_ok = False
    rendered = ""
    if any(asset for _url, asset in classified):
        parsed = parse_github_repo(repo_url)
        number = _issue_number(issue)
        if parsed and number:
            owner, repo = parsed
            html_ok, rendered, _err = fetch_issue_body_html(
                owner, repo, number, api=api
            )
    images: list[IssuePicture] = []
    dropped: list[str] = []
    for url, asset in classified:
        if not asset:
            images.append(IssuePicture(url=url))
            continue
        signed = signed_attachment_url(rendered, asset) if html_ok else ""
        if signed:
            try:
                data, mime = fetcher(signed)
            except (OSError, ValueError, urllib.error.URLError, TimeoutError):
                dropped.append(url)
                continue
            if not data:
                dropped.append(url)
                continue
            images.append(IssuePicture(data=data, mime_type=mime))
            continue
        if html_ok and _public_attachment_src(rendered, asset):
            images.append(IssuePicture(url=url))
            continue
        dropped.append(url)
    return images, dropped


def fetch_issue_body_html(
    owner: str,
    repo: str,
    number: str,
    *,
    api: Optional[GitHubRequest] = None,
) -> tuple[bool, str, str]:
    """``(ok, body_html, error)``. HTML is what rewrites private attachments."""
    client = _client(api)
    ok, payload, err = client(
        "GET",
        _api_path("repos", owner, repo, "issues", number),
        accept=ISSUE_HTML_ACCEPT,
    )
    if not ok or not isinstance(payload, dict):
        return False, "", err or "Issue HTML unavailable"
    return True, str(payload.get("body_html") or ""), ""


def signed_attachment_url(body_html: str, asset_id: str) -> str:
    """Signed ``private-user-images`` URL for this asset, or ``""``."""
    if not asset_id:
        return ""
    text = html.unescape(body_html or "")
    for match in _HTML_IMAGE.finditer(text):
        src = html.unescape(match.group(1).strip())
        parsed = urlparse(src)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or host != _PRIVATE_IMAGE_HOST:
            continue
        if asset_id not in (parsed.path or ""):
            continue
        return src
    return ""


def download_image(url: str) -> tuple[bytes, str]:
    """Bytes and mime type for a signed private-user-images URL.

    Refuses every other host. The signed URL already carries its JWT, so
    this request sends no GitHub token.
    """
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or host != _PRIVATE_IMAGE_HOST
        or parsed.username
        or parsed.password
    ):
        raise ValueError("refusing image host")
    request = urllib.request.Request(url, headers={"User-Agent": "SamDesk"})
    with urllib.request.urlopen(request, timeout=GH_TIMEOUT_SEC) as response:
        header = response.headers.get("Content-Type") or ""
        length = response.headers.get("Content-Length") or ""
        if length.isdigit() and int(length) > MAX_PROMPT_IMAGE_BYTES:
            raise ValueError("image too large")
        data = response.read(MAX_PROMPT_IMAGE_BYTES + 1)
    if len(data) > MAX_PROMPT_IMAGE_BYTES:
        raise ValueError("image too large")
    return data, _image_mime(header, data)


def _public_attachment_src(body_html: str, asset_id: str) -> bool:
    """True when the rendered ``<img>`` still points at the public asset URL."""
    text = html.unescape(body_html or "")
    needle = f"github.com/user-attachments/assets/{asset_id}"
    for match in _HTML_IMAGE.finditer(text):
        src = html.unescape(match.group(1).strip())
        host = (urlparse(src).hostname or "").lower()
        if host in ("github.com", "www.github.com") and needle in src:
            return True
    return False


def _attachment_asset_id(url: str) -> str:
    match = _USER_ATTACHMENT.match((url or "").strip())
    return match.group(1) if match else ""


def _issue_number(issue: str) -> str:
    text = (issue or "").strip().lstrip("#")
    return text if text.isdigit() else ""


def _image_mime(header: str, data: bytes) -> str:
    mime = (header or "").split(";", 1)[0].strip().lower()
    if mime.startswith("image/"):
        return mime
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    raise ValueError(f"not an image ({mime or 'unknown'})")


def check_repo(
    owner: str,
    repo: str,
    *,
    api: Optional[GitHubRequest] = None,
    if_none_match: str = "",
) -> GitHubResult:
    """Whether REST can see this repo. ``(ok, error)``.

    ``if_none_match`` is forwarded as ``If-None-Match`` when it is non-empty.
    A 304 is success (``not_modified``) and does not spend the primary rate
    limit. Budget fields from ``github_request`` are copied onto the result.
    """
    kwargs: dict[str, Any] = {}
    match = (if_none_match or "").strip()
    if match:
        kwargs["if_none_match"] = match
    result = _client(api)("GET", _api_path("repos", owner, repo), **kwargs)
    ok, _payload, err = result
    text = "" if ok else (err or "Connection failed")
    return GitHubResult((bool(ok), text), **_meta_from(result))


def list_branches(
    owner: str,
    repo: str,
    *,
    api: Optional[GitHubRequest] = None,
    if_none_match: str = "",
    limit: int = ISSUE_LIST_LIMIT,
) -> GitHubResult:
    """Branch names on the repo, in GitHub's order. ``(ok, names, error)``.

    ``names`` is ``None`` on a conditional 304 (``not_modified``): the list is
    unchanged and the caller keeps what it has. ``if_none_match`` is sent on
    the first page. A short page is the whole list. A full page walks the rest
    through :func:`_get_pages`. More than ``limit`` names is an error, the same
    rule as the other GitHub lists. Budget fields from the call that decided
    the outcome are copied onto the result.
    """
    client = _client(api)
    path = _api_path("repos", owner, repo, "branches")
    cap = max(0, int(limit))
    if cap == 0:
        return GitHubResult((True, [], ""))
    per_page = min(GITHUB_PER_PAGE, cap)
    kwargs: dict[str, Any] = {"query": {"per_page": per_page, "page": 1}}
    match = (if_none_match or "").strip()
    if match:
        kwargs["if_none_match"] = match
    result = client("GET", path, **kwargs)
    try:
        ok, payload, err = result
    except (TypeError, ValueError):
        return GitHubResult((False, None, "Invalid GitHub response"), **_meta_from(result))
    meta = _meta_from(result)
    if not ok:
        return GitHubResult((False, None, err or "Failed to list branches"), **meta)
    if meta["not_modified"]:
        return GitHubResult((True, None, ""), **meta)
    if not isinstance(payload, list):
        return GitHubResult((False, None, "Invalid GitHub JSON"), **meta)
    if len(payload) < per_page:
        return GitHubResult((True, _branch_names(payload), ""), **meta)
    ok, rows, err = _get_pages(client, path, {}, cap)
    if not ok:
        return GitHubResult((False, None, err or "Failed to list branches"), **meta)
    return GitHubResult((True, _branch_names(rows), ""), **meta)


def _branch_names(payload: list[Any]) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for item in payload:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names


def list_repo_labels(
    owner: str,
    repo: str,
    *,
    api: Optional[GitHubRequest] = None,
    limit: int = ISSUE_LIST_LIMIT,
) -> tuple[bool, list[str], str]:
    """Every issue label defined on the repo, for a gate's target dropdown."""
    ok, payload, err = _get_pages(
        _client(api),
        _api_path("repos", owner, repo, "labels"),
        {},
        limit,
    )
    if not ok:
        return False, [], err or "Failed to list labels"
    names = [
        str(item.get("name") or "")
        for item in payload
        if isinstance(item, dict)
    ]
    return True, [name for name in names if name], ""


def list_labeled_issues(
    owner: str,
    repo: str,
    label: str,
    *,
    api: Optional[GitHubRequest] = None,
    limit: int = ISSUE_LIST_LIMIT,
) -> tuple[bool, list[GateIssue], str]:
    """Open issues carrying ``label``, newest listing first.

    One REST list (paginated) rather than a ``gh issue list`` subprocess.
    Pull requests also appear on the issues endpoint; they are dropped so a
    gate's board is issues only.
    """
    ok, payload, err = _get_pages(
        _client(api),
        _api_path("repos", owner, repo, "issues"),
        {
            "state": "open",
            "labels": label,
            "sort": "created",
            "direction": "desc",
        },
        limit,
    )
    if not ok:
        return False, [], err or "Failed to list issues"

    issues: list[GateIssue] = []
    for item in payload:
        if not isinstance(item, dict) or item.get("pull_request"):
            continue
        number = item.get("number")
        if number is None:
            continue
        issues.append(
            GateIssue(
                number=int(number),
                title=item.get("title") or f"Issue #{number}",
                body=item.get("body") or "",
                url=str(item.get("html_url") or ""),
            )
        )
    return True, issues, ""


def closing_issue_numbers(body: str) -> list[int]:
    """Issue numbers a pull request body asks GitHub to close.

    Keywords match GitHub's own set (``close`` / ``fix`` / ``resolve`` and
    their tense variants), any capitalization. ``#N`` that only appears
    inside a URL is not a reference, and the same number is returned once.
    """
    text = body or ""
    urls = [match.span() for match in _URL.finditer(text)]
    found: list[int] = []
    for match in _CLOSING_REF.finditer(text):
        start, end = match.span()
        inside_url = any(
            url_start <= start < url_end or url_start < end <= url_end
            for url_start, url_end in urls
        )
        if inside_url:
            continue
        number = int(match.group(1))
        if number not in found:
            found.append(number)
    return found


def github_issue_kind(
    owner: str,
    repo: str,
    number: int,
    *,
    api: Optional[GitHubRequest] = None,
) -> str:
    """``issue``, ``pull``, or ``""`` when the number cannot be read.

    Issue and pull numbers share one sequence. Merge Resolver stores a pull
    number in the same ``issue`` field Issue Selector uses for a ticket, so
    callers have to tell them apart before writing a label or ``Closes #N``.
    """
    ok, payload, _err = _client(api)(
        "GET",
        _api_path("repos", owner, repo, "issues", str(int(number))),
    )
    if not ok or not isinstance(payload, dict):
        return ""
    if payload.get("pull_request"):
        return "pull"
    return "issue"


def link_pr_to_issue(
    owner: str,
    repo: str,
    pr_number: int,
    issue_number: int,
    *,
    api: Optional[GitHubRequest] = None,
) -> tuple[bool, str]:
    """Append ``Closes #<issue>`` to a pull request body if it is not there yet.

    The agent is not the mechanism. The factory writes the keyword when it
    first records the pull URL, so a merge into ``dev`` can still be matched.
    """
    client = _client(api)
    path = _api_path("repos", owner, repo, "pulls", str(int(pr_number)))
    ok, payload, err = client("GET", path)
    if not ok or not isinstance(payload, dict):
        return False, err or "Failed to read pull request"
    body = str(payload.get("body") or "")
    issue = int(issue_number)
    if issue in closing_issue_numbers(body):
        return True, ""
    line = f"Closes #{issue}"
    updated = f"{body.rstrip()}\n\n{line}\n" if body.strip() else f"{line}\n"
    ok, _payload, err = client("PATCH", path, body={"body": updated})
    if not ok:
        return False, err or "Failed to update pull request"
    return True, ""


def close_completed_issue(
    owner: str,
    repo: str,
    number: int,
    *,
    commit: str = "",
    api: Optional[GitHubRequest] = None,
) -> tuple[bool, str]:
    """Close an issue as completed. ``(ok, error)``.

    ``commit`` is the merge commit. GitHub links a bare SHA in a comment, so
    the issue shows which commit closed it even though ``dev`` is not the
    default branch.
    """
    client = _client(api)
    issue = str(int(number))
    sha = (commit or "").strip()
    if sha:
        ok, _payload, err = client(
            "POST",
            _api_path("repos", owner, repo, "issues", issue, "comments"),
            body={"body": f"Closed in {sha}"},
        )
        if not ok:
            return False, err or "Failed to comment on issue"
    ok, _payload, err = client(
        "PATCH",
        _api_path("repos", owner, repo, "issues", issue),
        body={"state": "closed", "state_reason": "completed"},
    )
    if not ok:
        return False, err or "Failed to close issue"
    return True, ""


def apply_pull_lifecycle(
    owner: str,
    repo: str,
    body: str,
    *,
    merged: bool,
    commit: str = "",
    api: Optional[GitHubRequest] = None,
) -> int:
    """Close linked issues when a pull merges. Return how many closed.

    A pull that closed without merging touches nothing; the issue stays open.
    ``dev`` is not the default branch, so GitHub will not do this itself.
    ``commit`` is the merge commit noted on each issue.
    """
    if not merged:
        return 0
    numbers = closing_issue_numbers(body)
    closed = 0
    for number in numbers:
        ok, _err = close_completed_issue(
            owner, repo, number, commit=commit, api=api
        )
        if ok:
            closed += 1
    return closed


def _mergeable_value(item: Any) -> Optional[bool]:
    """GitHub's ``mergeable`` flag, or None when it is missing or still null."""
    if not isinstance(item, Mapping) or "mergeable" not in item:
        return None
    flag = item.get("mergeable")
    if flag is True:
        return True
    if flag is False:
        return False
    return None


def _open_pull(owner: str, repo: str, item: Any) -> Optional[GatePullRequest]:
    """One pull from a list payload, or None when the item has no number."""
    if not isinstance(item, dict):
        return None
    number = item.get("number")
    if number is None:
        return None
    head = item.get("head") if isinstance(item.get("head"), dict) else {}
    base_info = item.get("base") if isinstance(item.get("base"), dict) else {}
    n = int(number)
    return GatePullRequest(
        number=n,
        title=str(item.get("title") or f"PR #{n}"),
        url=str(item.get("html_url") or item.get("url") or "")
        or f"https://github.com/{owner}/{repo}/pull/{n}",
        branch=str(head.get("ref") or item.get("headRefName") or ""),
        base=str(base_info.get("ref") or item.get("baseRefName") or ""),
        mergeable=_mergeable_value(item),
    )


def _score_mergeable(
    client: GitHubRequest,
    owner: str,
    repo: str,
    prs: list[GatePullRequest],
) -> Optional[GitHubResult]:
    """Fill ``mergeable`` from ``GET /pulls/{n}``. None means the list stands.

    A returned result is a failure (including rate limit) and replaces the
    list. A 404 drops that pull. Null stays null: GitHub is still scoring.
    """
    kept: list[GatePullRequest] = []
    for pr in prs:
        result = client(
            "GET",
            _api_path("repos", owner, repo, "pulls", str(int(pr.number))),
        )
        meta = _meta_from(result)
        try:
            ok, payload, err = result
        except (TypeError, ValueError):
            return GitHubResult((False, [], "Invalid GitHub response"), **meta)
        err = "" if not err else str(err)
        if meta["rate_limited"] or "rate limit" in err.lower():
            meta["rate_limited"] = True
            return GitHubResult(
                (False, [], err or "HTTP 429: Rate limit exceeded"), **meta
            )
        if not ok:
            if _is_http_not_found(err):
                continue
            return GitHubResult(
                (
                    False,
                    [],
                    err or f"Failed to read mergeable for PR #{int(pr.number)}",
                ),
                **meta,
            )
        if not isinstance(payload, dict):
            return GitHubResult((False, [], "Invalid GitHub JSON"), **meta)
        pr.mergeable = _mergeable_value(payload)
        kept.append(pr)
    prs[:] = kept
    return None


def list_open_prs(
    owner: str,
    repo: str,
    *,
    api: Optional[GitHubRequest] = None,
    limit: int = ISSUE_LIST_LIMIT,
    if_none_match: str = "",
    resolve_mergeable: bool = False,
) -> GitHubResult:
    """Every open pull request. ``(ok, pulls, error)``.

    ``pulls`` is ``None`` on a conditional 304 (``not_modified``): the list is
    unchanged. ``if_none_match`` is sent on the first page. A pull with no
    number is skipped. ``mergeable`` is copied from the list payload when the
    field is present.

    ``resolve_mergeable`` reads ``GET /pulls/{number}`` afterwards. The list
    endpoint leaves ``mergeable`` null, so that is how a caller tells a
    mergeable pull, a conflict, and a pull GitHub is still scoring. A 404
    drops that pull. A failed read or a rate limit aborts the whole list. The
    list call's ``ETag`` is the one kept when scoring succeeds. A failed read
    is an error, not an empty queue.
    """
    client = _client(api)
    path = _api_path("repos", owner, repo, "pulls")
    query = {
        "state": "open",
        "sort": "created",
        "direction": "desc",
    }
    cap = max(0, int(limit))
    if cap == 0:
        return GitHubResult((True, [], ""))
    per_page = min(GITHUB_PER_PAGE, cap)
    kwargs: dict[str, Any] = {"query": {**query, "per_page": per_page, "page": 1}}
    match = (if_none_match or "").strip()
    if match:
        kwargs["if_none_match"] = match
    result = client("GET", path, **kwargs)
    try:
        ok, payload, err = result
    except (TypeError, ValueError):
        return GitHubResult((False, [], "Invalid GitHub response"), **_meta_from(result))
    meta = _meta_from(result)
    if not ok:
        return GitHubResult(
            (False, [], err or "Failed to list pull requests"), **meta
        )
    if meta["not_modified"]:
        return GitHubResult((True, None, ""), **meta)
    if not isinstance(payload, list):
        return GitHubResult((False, [], "Invalid GitHub JSON"), **meta)
    if len(payload) < per_page:
        items = payload
    else:
        ok, items, err = _get_pages(client, path, query, cap)
        if not ok:
            failed = dict(meta)
            if err and "rate limit" in str(err).lower():
                failed["rate_limited"] = True
            return GitHubResult(
                (False, [], err or "Failed to list pull requests"), **failed
            )
    prs = [pr for item in items if (pr := _open_pull(owner, repo, item)) is not None]
    if resolve_mergeable:
        failed = _score_mergeable(client, owner, repo, prs)
        if failed is not None:
            return failed
    return GitHubResult((True, prs, ""), **meta)


def _listed_base(base_info: Any, item: Mapping[str, Any], base: Optional[str]) -> str:
    """Branch a pull merges into. The query base fills a missing ref."""
    named = str(base_info.get("ref") or item.get("baseRefName") or "")
    if named or base is None:
        return named
    return str(base)


def list_merge_prs(
    owner: str,
    repo: str,
    verdict: str,
    *,
    api: Optional[GitHubRequest] = None,
    base: Optional[str] = DEFAULT_STARTING_REF,
    limit: int = ISSUE_LIST_LIMIT,
    unscored: Optional[list[int]] = None,
) -> tuple[bool, list[GatePullRequest], str]:
    """Open PRs whose GitHub ``mergeable`` field is ``verdict``.

    ``base`` limits the list to pulls into that branch. ``None`` lists every
    base. Callers that omit ``base`` still get ``DEFAULT_STARTING_REF``
    (``dev``). ``MERGE_CHECK_SUCCESS`` is ``mergeable: true``;
    ``MERGE_CHECK_FAILURE`` is ``mergeable: false``. The pull list leaves the
    field null, so each open pull is read with ``GET /pulls/{number}``. A
    null result (GitHub still calculating) is omitted from the returned list.
    When ``unscored`` is provided, those pull numbers are appended there so a
    caller can tell "not scored yet" from "left this queue". A failed read
    aborts the list; a 404 means that pull is gone and is neither queued nor
    unscored.
    """
    wanted = (verdict or "").strip().lower()
    if wanted not in (MERGE_CHECK_SUCCESS, MERGE_CHECK_FAILURE):
        return False, [], f"Unknown merge verdict {verdict!r}"

    query: dict[str, Any] = {
        "state": "open",
        "sort": "created",
        "direction": "desc",
    }
    if base is not None:
        query["base"] = base
    client = _client(api)
    ok, payload, err = _get_pages(
        client,
        _api_path("repos", owner, repo, "pulls"),
        query,
        limit,
    )
    if not ok:
        return False, [], err or "Failed to list pull requests"

    prs: list[GatePullRequest] = []
    pending_unscored: list[int] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        number = item.get("number")
        if number is None:
            continue
        head = item.get("head") if isinstance(item.get("head"), dict) else {}
        base_info = item.get("base") if isinstance(item.get("base"), dict) else {}
        n = int(number)
        scored = _native_merge_verdict(item)
        if scored is None:
            scored, read_err, missing = _pull_native_merge_verdict(
                client, owner, repo, n
            )
            if read_err:
                return False, [], read_err
            if missing:
                continue
        if scored is None:
            pending_unscored.append(n)
            continue
        if scored != wanted:
            continue
        prs.append(
            GatePullRequest(
                number=n,
                title=item.get("title") or f"PR #{n}",
                url=str(item.get("html_url") or item.get("url") or "")
                or f"https://github.com/{owner}/{repo}/pull/{n}",
                branch=str(head.get("ref") or item.get("headRefName") or ""),
                base=_listed_base(base_info, item, base),
            )
        )
    if unscored is not None:
        unscored.extend(pending_unscored)
    return True, prs, ""


def _client(api: Optional[GitHubRequest]) -> GitHubRequest:
    return github_request if api is None else api


def _api_path(*parts: str) -> str:
    return "/" + "/".join(urllib.parse.quote(str(part), safe="") for part in parts)


def _get_pages(
    api: GitHubRequest,
    path: str,
    query: Mapping[str, Any],
    limit: int,
) -> tuple[bool, list[Any], str]:
    """Walk ``page=`` until a short page; ``ok`` only when there are at most ``limit`` items.

    More than ``limit`` rows is ``ok=False`` however the limit falls against
    the page size: a board must not look complete when GitHub has more.
    """
    cap = max(0, int(limit))
    if cap == 0:
        return True, [], ""
    per_page = min(GITHUB_PER_PAGE, cap)
    collected: list[Any] = []
    page = 1
    while len(collected) < cap:
        params = dict(query)
        params["per_page"] = per_page
        params["page"] = page
        ok, payload, err = api("GET", path, query=params)
        if not ok:
            return False, [], err
        if not isinstance(payload, list):
            return False, [], "Invalid GitHub JSON"
        collected.extend(payload)
        if len(collected) > cap:
            return False, [], f"GitHub list exceeded {cap} items"
        if len(payload) < per_page:
            return True, collected, ""
        page += 1
    # The cap landed on a full page. The next page uses the same page size;
    # GitHub page numbers are relative to ``per_page``.
    params = dict(query)
    params["per_page"] = per_page
    params["page"] = page
    ok, extra, err = api("GET", path, query=params)
    if not ok:
        return False, [], err
    if not isinstance(extra, list):
        return False, [], "Invalid GitHub JSON"
    if extra:
        return False, [], f"GitHub list exceeded {cap} items"
    return True, collected[:cap], ""


def _native_merge_verdict(payload: Any) -> Optional[str]:
    """GitHub's own mergeability: ``true`` / ``false`` / not yet computed."""
    if not isinstance(payload, dict):
        return None
    flag = payload.get("mergeable")
    if flag is True:
        return MERGE_CHECK_SUCCESS
    if flag is False:
        return MERGE_CHECK_FAILURE
    return None


def _pull_native_merge_verdict(
    api: GitHubRequest, owner: str, repo: str, number: int
) -> tuple[Optional[str], str, bool]:
    """``GET /pulls/{n}`` — the list endpoint leaves ``mergeable`` null.

    Returns ``(verdict, error, missing)``. ``verdict`` is success, failure,
    or None while GitHub is still calculating. ``error`` is set when the GET
    fails for a reason other than 404. ``missing`` is True when the pull is
    gone, so the caller does not treat a deleted pull as still unscored.
    """
    ok, payload, err = api(
        "GET",
        _api_path("repos", owner, repo, "pulls", str(int(number))),
    )
    if not ok:
        if _is_http_not_found(err or ""):
            return None, "", True
        return (
            None,
            err or f"Failed to read mergeable for PR #{int(number)}",
            False,
        )
    if not isinstance(payload, dict):
        return None, "Invalid GitHub JSON", False
    return _native_merge_verdict(payload), "", False


def _github_result(ok: bool, payload: Any, error: str, **meta: Any) -> GitHubResult:
    return GitHubResult((ok, payload, error), **meta)


def _meta_from(result: Any) -> dict[str, Any]:
    return {
        "etag": str(getattr(result, "etag", "") or ""),
        "remaining": getattr(result, "remaining", None),
        "reset_at": getattr(result, "reset_at", None),
        "retry_after": getattr(result, "retry_after", None),
        "not_modified": bool(getattr(result, "not_modified", False)),
        "rate_limited": bool(getattr(result, "rate_limited", False)),
    }


def _rate_meta(headers: Any) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "etag": "",
        "remaining": None,
        "reset_at": None,
        "retry_after": None,
        "not_modified": False,
        "rate_limited": False,
    }
    if headers is None:
        return meta
    meta["etag"] = _header(headers, "ETag")
    meta["remaining"] = _optional_int(_header(headers, "X-RateLimit-Remaining"))
    meta["reset_at"] = _optional_int(_header(headers, "X-RateLimit-Reset"))
    meta["retry_after"] = _optional_float(_header(headers, "Retry-After"))
    return meta


def _header(headers: Any, name: str) -> str:
    getter = getattr(headers, "get", None)
    if getter is None:
        return ""
    try:
        value = getter(name)
    except Exception:
        return ""
    if value is None:
        return ""
    return str(value).strip()


def _optional_int(text: str) -> Optional[int]:
    if not text:
        return None
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


def _optional_float(text: str) -> Optional[float]:
    if not text:
        return None
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _is_rate_limited(
    code: int,
    message: str,
    remaining: Optional[int],
    retry_after: Optional[float],
) -> bool:
    """A 403 that still has budget is a permissions error, not a spent token."""
    if code == 429:
        return True
    if "rate limit" in (message or "").lower():
        return True
    if code == 403 and remaining == 0:
        return True
    if code == 403 and retry_after is not None:
        return True
    return False


def _github_http_error(exc: urllib.error.HTTPError) -> str:
    try:
        raw = exc.read().decode("utf-8", errors="replace")
    except Exception:
        raw = ""
    message = str(exc.reason or "GitHub request failed")
    if raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            message = raw.strip()
        else:
            if isinstance(parsed, dict) and parsed.get("message"):
                message = str(parsed["message"])
    return f"HTTP {exc.code}: {message}"


def _is_http_not_found(err: str) -> bool:
    text = (err or "").strip()
    return text.startswith("HTTP 404") or text.startswith("404")


def _is_timeout(reason: Any) -> bool:
    if isinstance(reason, TimeoutError):
        return True
    return "timed out" in str(reason or "").lower()
