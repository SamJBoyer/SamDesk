"""What every human gate reads off GitHub, defined once.

A **human gate** is a node where a person decides that a step may proceed:
WorkDispatcher hands an agent-ready ticket to a factory, AutoIntegrate sends an
agent at a pull request that stopped merging. What pressing the button means is
different enough that the two are separate nodes with separate wiring — see
``Nodes/WorkDispatcher`` and ``Nodes/AutoIntegrate``. WorkDispatcher still reads issue labels.
AutoIntegrate and PRManager read GitHub's own ``mergeable`` field on each
open pull request: ``false`` is AutoIntegrate's queue, ``true`` is
PRManager's. GitHub calculates that field whenever the head or the base
moves, so this repo does not post a merge check of its own. The list
endpoint leaves ``mergeable`` null; ``list_merge_prs`` reads it from
``GET /pulls/{number}``. A pull GitHub has not scored yet stays off both
queues until the field is ``true`` or ``false``. Callers that pass
``unscored`` learn those numbers: null is not the same as leaving the
queue. A failed read is an error, not an empty queue.

Reads go through GitHub's REST API (``github_request``), not the ``gh`` CLI:
one HTTP call lists a page of issues with bodies, which is what the
WorkDispatcher poll needs. ``api`` is injected so a caller (or the integration
suite) can swap ``github_request`` for a stand-in; looking it up at call time
means patching ``megadesk_contracts.human_gate.github_request`` is enough.

Issue labels are one state machine, updated from the factory (which is still
running when the canvas is closed), not from the dispatcher click.
``issue_status`` moves a ticket between ``agent-ready``, ``dispatched``,
``in-progress``, ``in-review``, and ``agent-failed``. Merges into ``dev`` do
not close issues by themselves — GitHub only honors ``Closes #N`` on the
default branch — so ``apply_pull_lifecycle`` does that from the workflow.
"""

from __future__ import annotations

import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import urlparse

from megadesk_contracts.wire.factory import DEFAULT_STARTING_REF

GH_TIMEOUT_SEC = 15
ISSUE_LIST_LIMIT = 100
GITHUB_API_URL = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"
GITHUB_PER_PAGE = 100
LABEL_CREATE_COLOR = "D93F0B"

LABEL_AGENT_READY = "agent-ready"
LABEL_DISPATCHED = "dispatched"
LABEL_IN_PROGRESS = "in-progress"
LABEL_IN_REVIEW = "in-review"
LABEL_AGENT_FAILED = "agent-failed"

# Every label the lifecycle writes. Moving to one drops the others.
LIFECYCLE_LABELS = (
    LABEL_AGENT_READY,
    LABEL_DISPATCHED,
    LABEL_IN_PROGRESS,
    LABEL_IN_REVIEW,
    LABEL_AGENT_FAILED,
)

_LABEL_COLORS = {
    LABEL_AGENT_READY: "0E8A16",
    LABEL_DISPATCHED: "1D76DB",
    LABEL_IN_PROGRESS: "FBCA04",
    LABEL_IN_REVIEW: "5319E7",
    LABEL_AGENT_FAILED: "B60205",
}

# ``Closes #N`` and the other GitHub closing keywords. ``dev`` is not the
# default branch, so this pattern is what the workflow acts on. A ``#N``
# inside a URL is not a keyword. A colon after the keyword is optional,
# matching GitHub. Fenced and inline code are removed before the search.
_CLOSING_REF = re.compile(
    r"(?<![A-Za-z0-9])(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+#(\d+)\b",
    re.IGNORECASE,
)
_URL = re.compile(r"https?://[^\s)>\]]+")
_FENCED_CODE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_BARE_ID = re.compile(
    r"\b(?:bc-[A-Za-z0-9-]+|"
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|"
    r"[0-9a-fA-F]{16,})\b"
)
_COMMENT_LIMIT = 160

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
    "LABEL_AGENT_FAILED",
    "LABEL_AGENT_READY",
    "LABEL_DISPATCHED",
    "LABEL_IN_PROGRESS",
    "LABEL_IN_REVIEW",
    "LIFECYCLE_LABELS",
    "MERGE_CHECK_FAILURE",
    "MERGE_CHECK_SUCCESS",
    "apply_pull_lifecycle",
    "check_repo",
    "IssuePicture",
    "closing_issue_numbers",
    "close_completed_issue",
    "extract_issue_pictures",
    "github_issue_kind",
    "github_request",
    "issue_status",
    "latest_issue_comment",
    "link_pr_to_issue",
    "list_labeled_issues",
    "list_merge_prs",
    "list_open_pr_texts",
    "list_repo_labels",
    "normalize_repo_url",
    "parse_github_repo",
    "reconcile_stuck_issues",
    "relabel_issue",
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


@dataclass
class GatePullRequest:
    """One open PR whose GitHub ``mergeable`` field has been scored."""

    number: int
    title: str
    url: str
    branch: str
    base: str


def resolve_github_token() -> str:
    """``GH_TOKEN``, else ``GITHUB_TOKEN``. Empty means the REST client cannot auth."""
    return (
        os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    ).strip()


def github_request(
    method: str,
    path: str,
    *,
    query: Optional[Mapping[str, Any]] = None,
    body: Any = None,
    accept: str = "",
) -> tuple[bool, Any, str]:
    """One GitHub REST call. ``(ok, parsed_json, error)``; never raises.

    ``path`` is the API path including the leading slash
    (``/repos/acme/widgets/issues``). ``parsed_json`` is ``None`` on empty
    bodies (204) and on failure.
    """
    token = resolve_github_token()
    if not token:
        return False, None, "GH_TOKEN or GITHUB_TOKEN is not set"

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
        "User-Agent": "MegaDesk",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
    }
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
    except urllib.error.HTTPError as exc:
        return False, None, _github_http_error(exc)
    except urllib.error.URLError as exc:
        reason = exc.reason
        if _is_timeout(reason):
            return False, None, "GitHub API timed out"
        return False, None, str(reason or exc)
    except TimeoutError:
        return False, None, "GitHub API timed out"

    if not raw.strip():
        return True, None, ""
    try:
        return True, json.loads(raw), ""
    except json.JSONDecodeError as exc:
        return False, None, f"Invalid GitHub JSON: {exc}"


def parse_github_repo(git_url: str) -> Optional[tuple[str, str]]:
    """Extract (owner, repo) from common GitHub URL forms."""
    url = (git_url or "").strip()
    if not url:
        return None

    ssh = re.match(r"git@github\.com:([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    if ssh:
        return ssh.group(1), ssh.group(2)

    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    parsed = urlparse(url)
    if parsed.hostname not in ("github.com", "www.github.com"):
        return None

    parts = [p for p in parsed.path.strip("/").split("/") if p]
    if len(parts) < 2:
        return None

    owner, repo = parts[0], parts[1]
    if repo.endswith(".git"):
        repo = repo[:-4]
    return owner, repo


def normalize_repo_url(git_url: str, owner: str, repo: str) -> str:
    return f"https://github.com/{owner}/{repo}"


def extract_issue_pictures(body: str) -> list[str]:
    """Image URLs embedded in a GitHub issue body, in document order.

    WorkDispatcher puts these on the order so a factory can attach them as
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
    request = urllib.request.Request(url, headers={"User-Agent": "MegaDesk"})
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
    owner: str, repo: str, *, api: Optional[GitHubRequest] = None
) -> tuple[bool, str]:
    """Whether REST can see this repo at all. ``(ok, error)``."""
    ok, _payload, err = _client(api)("GET", _api_path("repos", owner, repo))
    return (True, "") if ok else (False, err or "Connection failed")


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
            )
        )
    return True, issues, ""


def relabel_issue(
    owner: str,
    repo: str,
    number: int,
    *,
    add: str = LABEL_IN_PROGRESS,
    remove: str = LABEL_AGENT_READY,
    api: Optional[GitHubRequest] = None,
) -> tuple[bool, str]:
    """Move an issue from one label onto another. ``(ok, error)``.

    ``add`` is created on the repo if missing; a create that fails because
    the label already exists is ignored. The factory lifecycle uses
    ``issue_status``, which moves among every lifecycle label at once.
    """
    client = _client(api)
    issue = str(int(number))
    if add:
        client(
            "POST",
            _api_path("repos", owner, repo, "labels"),
            body={"name": add, "color": LABEL_CREATE_COLOR},
        )
        ok, _payload, err = client(
            "POST",
            _api_path("repos", owner, repo, "issues", issue, "labels"),
            body={"labels": [add]},
        )
        if not ok:
            return False, err or "Failed to update issue labels"
    if remove and remove != add:
        ok, _payload, err = client(
            "DELETE",
            _api_path("repos", owner, repo, "issues", issue, "labels", remove),
        )
        if not ok and not _is_http_not_found(err):
            return False, err or "Failed to update issue labels"
    return True, ""


def closing_issue_numbers(body: str) -> list[int]:
    """Issue numbers a pull request body asks GitHub to close.

    Keywords match GitHub's own set (``close`` / ``fix`` / ``resolve`` and
    their tense variants), any capitalization, with an optional colon.
    ``#N`` that only appears inside a URL, a fenced block, or inline code
    is not a reference, and the same number is returned once.
    """
    text = _INLINE_CODE.sub(" ", _FENCED_CODE.sub(" ", body or ""))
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

    Issue and pull numbers share one sequence. AutoIntegrate stores a pull
    number in the same ``issue`` field WorkDispatcher uses for a ticket, so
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


def issue_status(
    owner: str,
    repo: str,
    number: int,
    status: str,
    *,
    reason: str = "",
    api: Optional[GitHubRequest] = None,
) -> tuple[bool, str]:
    """Move a ticket onto one lifecycle label and drop the others.

    ``status`` is one of ``LIFECYCLE_LABELS``. ``agent-failed`` also posts
    ``reason`` as a short comment (no run ids, no logs) when a reason is
    given. ``(ok, error)``.
    """
    target = (status or "").strip()
    if target not in LIFECYCLE_LABELS:
        return False, f"Unknown issue status {status!r}"
    client = _client(api)
    issue = str(int(number))
    color = _LABEL_COLORS.get(target, LABEL_CREATE_COLOR)
    client(
        "POST",
        _api_path("repos", owner, repo, "labels"),
        body={"name": target, "color": color},
    )
    ok, _payload, err = client(
        "POST",
        _api_path("repos", owner, repo, "issues", issue, "labels"),
        body={"labels": [target]},
    )
    if not ok:
        return False, err or "Failed to update issue labels"
    for label in LIFECYCLE_LABELS:
        if label == target:
            continue
        ok, _payload, err = client(
            "DELETE",
            _api_path("repos", owner, repo, "issues", issue, "labels", label),
        )
        if not ok and not _is_http_not_found(err):
            return False, err or "Failed to update issue labels"
    if target == LABEL_AGENT_FAILED and (reason or "").strip():
        ok, _payload, err = client(
            "POST",
            _api_path("repos", owner, repo, "issues", issue, "comments"),
            body={"body": _failure_comment(reason)},
        )
        if not ok:
            return False, err or "Failed to comment on issue"
    return True, ""


def latest_issue_comment(
    owner: str,
    repo: str,
    number: int,
    *,
    api: Optional[GitHubRequest] = None,
) -> tuple[bool, str, str]:
    """``(ok, body, error)`` for the factory failure note, else the newest comment.

    Pages are walked until a short page. A comment that starts with
    ``agent-failed:`` wins over a later remark, so the tooltip stays the
    reason the factory wrote. ``""`` when the issue has no comments.
    """
    client = _client(api)
    path = _api_path("repos", owner, repo, "issues", str(int(number)), "comments")
    prefix = f"{LABEL_AGENT_FAILED}:"
    newest = ""
    failure = ""
    for page in range(1, 21):
        ok, payload, err = client(
            "GET",
            path,
            query={"per_page": GITHUB_PER_PAGE, "page": page},
        )
        if not ok:
            return False, "", err or "Failed to list issue comments"
        if not isinstance(payload, list) or not payload:
            break
        for item in payload:
            if not isinstance(item, dict):
                continue
            text = str(item.get("body") or "").strip()
            if not text:
                continue
            newest = text
            if text.lower().startswith(prefix):
                failure = text
        if len(payload) < GITHUB_PER_PAGE:
            break
    return True, failure or newest, ""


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


def list_open_pr_texts(
    owner: str,
    repo: str,
    *,
    api: Optional[GitHubRequest] = None,
    limit: int = ISSUE_LIST_LIMIT,
) -> tuple[bool, list[tuple[int, str]], str]:
    """``(number, title + body)`` for each open pull."""
    ok, payload, err = _get_pages(
        _client(api),
        _api_path("repos", owner, repo, "pulls"),
        {"state": "open", "sort": "created", "direction": "desc"},
        limit,
    )
    if not ok:
        return False, [], err or "Failed to list pull requests"
    texts: list[tuple[int, str]] = []
    for item in payload:
        if not isinstance(item, dict) or item.get("number") is None:
            continue
        title = str(item.get("title") or "")
        body = str(item.get("body") or "")
        texts.append((int(item["number"]), f"{title}\n{body}"))
    return True, texts, ""


def close_completed_issue(
    owner: str,
    repo: str,
    number: int,
    *,
    api: Optional[GitHubRequest] = None,
) -> tuple[bool, str]:
    """Close an issue as completed and drop the in-flight lifecycle labels."""
    client = _client(api)
    issue = str(int(number))
    ok, _payload, err = client(
        "PATCH",
        _api_path("repos", owner, repo, "issues", issue),
        body={"state": "closed", "state_reason": "completed"},
    )
    if not ok:
        return False, err or "Failed to close issue"
    for label in (LABEL_DISPATCHED, LABEL_IN_PROGRESS, LABEL_IN_REVIEW):
        ok, _payload, err = client(
            "DELETE",
            _api_path("repos", owner, repo, "issues", issue, "labels", label),
        )
        if not ok and not _is_http_not_found(err):
            return False, err or "Failed to update issue labels"
    return True, ""


def apply_pull_lifecycle(
    owner: str,
    repo: str,
    body: str,
    *,
    merged: bool,
    api: Optional[GitHubRequest] = None,
) -> int:
    """Close linked issues when a pull merges. Return how many closed.

    A pull that closed without merging moves those issues to ``agent-failed``
    and closes none. A number that is a pull request (the two share one
    sequence) is skipped. ``dev`` is not the default branch, so GitHub will
    not do this itself.
    """
    numbers = [
        number
        for number in closing_issue_numbers(body)
        if github_issue_kind(owner, repo, number, api=api) == "issue"
    ]
    if not merged:
        for number in numbers:
            issue_status(
                owner,
                repo,
                number,
                LABEL_AGENT_FAILED,
                reason="PR closed without merge",
                api=api,
            )
        return 0
    closed = 0
    for number in numbers:
        ok, _err = close_completed_issue(owner, repo, number, api=api)
        if ok:
            closed += 1
    return closed


def reconcile_stuck_issues(
    owner: str,
    repo: str,
    close_completed: Sequence[int],
    *,
    api: Optional[GitHubRequest] = None,
) -> tuple[int, int]:
    """Close known-merged tickets, then fail every other open ``in-progress`` issue.

    Returns ``(closed, failed)``. Numbers in ``close_completed`` are not also
    marked failed when the close did not stick; a person can retry the script.
    """
    closed = 0
    skip = {int(number) for number in close_completed}
    for number in skip:
        ok, _err = close_completed_issue(owner, repo, number, api=api)
        if ok:
            closed += 1
    ok, issues, _err = list_labeled_issues(
        owner, repo, LABEL_IN_PROGRESS, api=api
    )
    if not ok:
        return closed, 0
    failed = 0
    for issue in issues:
        if issue.number in skip:
            continue
        marked, _err = issue_status(
            owner,
            repo,
            issue.number,
            LABEL_AGENT_FAILED,
            reason="lost track of run",
            api=api,
        )
        if marked:
            failed += 1
    return closed, failed


def _failure_comment(reason: str) -> str:
    """One short sentence. Run ids and log dumps stay off the issue."""
    text = " ".join((reason or "").split())
    text = _BARE_ID.sub("", text)
    text = " ".join(text.split())
    if len(text) > _COMMENT_LIMIT:
        text = text[: _COMMENT_LIMIT - 3].rstrip() + "..."
    if not text:
        text = "run failed"
    prefix = f"{LABEL_AGENT_FAILED}:"
    if text.lower().startswith(prefix):
        return text
    return f"{prefix} {text}"


def list_merge_prs(
    owner: str,
    repo: str,
    verdict: str,
    *,
    api: Optional[GitHubRequest] = None,
    base: str = DEFAULT_STARTING_REF,
    limit: int = ISSUE_LIST_LIMIT,
    unscored: Optional[list[int]] = None,
) -> tuple[bool, list[GatePullRequest], str]:
    """Open PRs into ``base`` whose GitHub ``mergeable`` field is ``verdict``.

    ``MERGE_CHECK_SUCCESS`` is ``mergeable: true``; ``MERGE_CHECK_FAILURE``
    is ``mergeable: false``. The pull list leaves the field null, so each
    open pull is read with ``GET /pulls/{number}``. A null result (GitHub
    still calculating) is omitted from the returned list. When ``unscored``
    is provided, those pull numbers are appended there so a caller can tell
    "not scored yet" from "left this queue". A failed read aborts the list;
    a 404 means that pull is gone and is neither queued nor unscored.
    """
    wanted = (verdict or "").strip().lower()
    if wanted not in (MERGE_CHECK_SUCCESS, MERGE_CHECK_FAILURE):
        return False, [], f"Unknown merge verdict {verdict!r}"

    client = _client(api)
    ok, payload, err = _get_pages(
        client,
        _api_path("repos", owner, repo, "pulls"),
        {
            "state": "open",
            "base": base,
            "sort": "created",
            "direction": "desc",
        },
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
                base=str(base_info.get("ref") or item.get("baseRefName") or base),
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
    """Walk ``page=`` until ``limit`` items or a short page."""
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
        if len(payload) < per_page:
            break
        page += 1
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
