"""What every human gate reads off GitHub, defined once.

A **human gate** is a node where a person decides that a step may proceed:
WorkDispatcher hands an agent-ready ticket to a factory, AutoIntegrate sends an
agent at a pull request that stopped merging. What pressing the button means is
different enough that the two are separate nodes with separate wiring — see
``Nodes/HumanGates/README.md``. WorkDispatcher still reads issue labels.
AutoIntegrate and PRManager read the ``mergeable`` check
``.github/workflows/merge-check.yml`` posts on each PR head: failure is
AutoIntegrate's queue, success is PRManager's. When that check has not
spoken yet (a repo without the workflow, or a PR GitHub has not scored),
``list_merge_prs`` falls back to the pull's native ``mergeable`` field so a
new cloud PR is not invisible until Actions is installed.

Reads go through GitHub's REST API (``github_request``), not the ``gh`` CLI:
one HTTP call lists a page of issues with bodies, which is what the
WorkDispatcher poll needs. ``api`` is injected so a caller (or the integration
suite) can swap ``github_request`` for a stand-in; looking it up at call time
means patching ``megadesk_contracts.human_gate.github_request`` is enough.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional
from urllib.parse import urlparse

from megadesk_contracts.wire.factory import DEFAULT_STARTING_REF

GH_TIMEOUT_SEC = 15
ISSUE_LIST_LIMIT = 100
GITHUB_API_URL = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"
GITHUB_PER_PAGE = 100
LABEL_CREATE_COLOR = "D93F0B"

LABEL_AGENT_READY = "agent-ready"
LABEL_IN_PROGRESS = "in-progress"

# Check name merge-check posts, and the only name AutoIntegrate / PRManager
# look for on ``statusCheckRollup``. Spelled again in
# ``.github/workflows/merge-check.yml``.
MERGE_CHECK_CONTEXT = "mergeable"
MERGE_CHECK_SUCCESS = "success"
MERGE_CHECK_FAILURE = "failure"

# GitHub issue bodies carry screenshots as markdown images or <img src>.
_MD_IMAGE = re.compile(r"!\[(?:[^\]]*)\]\((https?://[^)\s]+)\)")
_HTML_IMAGE = re.compile(
    r"<img\b[^>]*\bsrc=['\"](https?://[^'\"]+)['\"]",
    re.IGNORECASE,
)

_SUCCESS_STATES = frozenset({"SUCCESS"})
_FAILURE_STATES = frozenset({"FAILURE", "ERROR", "TIMED_OUT"})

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
    "LABEL_IN_PROGRESS",
    "MERGE_CHECK_CONTEXT",
    "MERGE_CHECK_FAILURE",
    "MERGE_CHECK_SUCCESS",
    "check_repo",
    "extract_issue_pictures",
    "github_request",
    "list_labeled_issues",
    "list_merge_prs",
    "list_repo_labels",
    "merge_check_verdict",
    "normalize_repo_url",
    "parse_github_repo",
    "relabel_issue",
    "resolve_github_token",
]


@dataclass
class GateIssue:
    """One open issue carrying the label a gate targets."""

    number: int
    title: str
    body: str = ""


@dataclass
class GatePullRequest:
    """One open PR merge-check has posted a ``mergeable`` status on."""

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
        "Accept": "application/vnd.github+json",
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

    WorkDispatcher does this when an operator clicks a ticket: ``agent-ready``
    comes off and ``in-progress`` goes on, so the gate's next poll does not
    offer the same issue again. ``add`` is created on the repo if missing;
    a create that fails because the label already exists is ignored.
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


def merge_check_verdict(rollup: Any) -> Optional[str]:
    """Latest ``mergeable`` signal on a PR: ``success``, ``failure``, or None.

    GitHub's Actions job on a PR does not re-run when ``dev`` moves, so
    merge-check posts a check named ``mergeable`` onto the PR head. A later
    check on the same SHA is a new run; the newest timestamp wins. The
    rollup can still contain a stale job named ``report``; only
    ``MERGE_CHECK_CONTEXT`` counts.

    Accepts GraphQL ``statusCheckRollup`` rows (camelCase) and REST
    check-runs (snake_case).
    """
    chosen: Optional[tuple[str, str]] = None
    for item in rollup or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("context") or "")
        if name != MERGE_CHECK_CONTEXT:
            continue
        raw = str(item.get("conclusion") or item.get("state") or "").upper()
        if raw in _SUCCESS_STATES:
            verdict = MERGE_CHECK_SUCCESS
        elif raw in _FAILURE_STATES:
            verdict = MERGE_CHECK_FAILURE
        else:
            continue
        when = str(
            item.get("completedAt")
            or item.get("completed_at")
            or item.get("startedAt")
            or item.get("started_at")
            or ""
        )
        if chosen is None or when >= chosen[0]:
            chosen = (when, verdict)
    return chosen[1] if chosen else None


def list_merge_prs(
    owner: str,
    repo: str,
    verdict: str,
    *,
    api: Optional[GitHubRequest] = None,
    base: str = DEFAULT_STARTING_REF,
    limit: int = ISSUE_LIST_LIMIT,
) -> tuple[bool, list[GatePullRequest], str]:
    """Open PRs into ``base`` whose latest mergeability is ``verdict``.

    The merge-check ``mergeable`` check-run wins when it exists. GitHub's
    pull list omits ``mergeable``, so an unchecked PR is scored with
    ``GET /pulls/{number}``.
    """
    wanted = (verdict or "").strip().lower()
    if wanted not in (MERGE_CHECK_SUCCESS, MERGE_CHECK_FAILURE):
        return False, [], f"Unknown merge-check verdict {verdict!r}"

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
    for item in payload:
        if not isinstance(item, dict):
            continue
        number = item.get("number")
        if number is None:
            continue
        head = item.get("head") if isinstance(item.get("head"), dict) else {}
        base_info = item.get("base") if isinstance(item.get("base"), dict) else {}
        sha = str(head.get("sha") or "")
        rollup = _check_runs_for_sha(client, owner, repo, sha)
        if rollup is None:
            return False, [], f"Failed to read mergeable check for PR #{int(number)}"
        scored = merge_check_verdict(rollup)
        if scored is None:
            scored = _native_merge_verdict(item)
        if scored is None:
            scored = _pull_native_merge_verdict(client, owner, repo, int(number))
        if scored != wanted:
            continue
        n = int(number)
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
) -> Optional[str]:
    """``GET /pulls/{n}`` — the list endpoint leaves ``mergeable`` null."""
    ok, payload, _err = api(
        "GET",
        _api_path("repos", owner, repo, "pulls", str(int(number))),
    )
    if not ok:
        return None
    return _native_merge_verdict(payload)


def _check_runs_for_sha(
    api: GitHubRequest, owner: str, repo: str, sha: str
) -> Optional[list[Any]]:
    if not sha:
        return []
    ok, payload, _err = api(
        "GET",
        _api_path("repos", owner, repo, "commits", sha, "check-runs"),
        query={"check_name": MERGE_CHECK_CONTEXT, "per_page": GITHUB_PER_PAGE},
    )
    if not ok:
        return None
    if isinstance(payload, dict):
        runs = payload.get("check_runs")
        return runs if isinstance(runs, list) else []
    if isinstance(payload, list):
        return payload
    return []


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
