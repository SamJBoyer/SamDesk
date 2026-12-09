"""Stand-ins for the parts of the chain that are not the seam under test.

``FakeGh`` removes GitHub (network, auth, rate limits) from the human gates'
poll loops by standing in for ``github_request``. ``FakeCloudFactory``
returns ``bc-`` agent ids and a canned PR URL instead of a Cursor-hosted VM,
including both failure modes a factory must separate. It implements
``samdesk_contracts.factory.AgentFactory``.
"""

from __future__ import annotations

import base64
import contextlib
import re
from dataclasses import dataclass
from typing import Any, Iterator, Mapping, Optional, Sequence
from urllib.parse import unquote

from samdesk_contracts.agent_errors import AgentStartupError
from samdesk_contracts.factory import RunHandle, RunStatus
from samdesk_contracts.wire import cloud as cloud_wire
from samdesk_contracts.wire import factory as factory_wire

from samdesk_contracts.human_gate import LABEL_AGENT_READY

DEFAULT_REPO_LABELS = (LABEL_AGENT_READY,)


@dataclass
class Issue:
    number: int
    title: str
    body: str = ""
    labels: tuple[str, ...] = (LABEL_AGENT_READY,)
    state: str = "open"
    state_reason: str = ""


@dataclass
class PullRequest:
    """What GitHub REST ``/pulls`` knows about a PR."""

    number: int
    head: str
    base: str = "dev"
    url: str = ""
    title: str = ""
    state: str = "open"
    sha: str = ""
    mergeable: Optional[bool] = None
    body: str = ""


class FakeGh:
    """Canned GitHub REST stand-in for the human gates.

    Answers the REST paths ``github_request`` uses: repo GET, branches, labels,
    issues, issue label add/remove, pulls, and contents. ``PATCH /pulls/{n}`` with ``state``
    updates that pull (``pr_closes`` counts ``closed``). Fails loudly on
    anything else so a changed path surfaces as a test failure rather than a
    hang. Issue lists
    filter by ``labels`` / ``state`` the way GitHub does; pull lists filter
    by ``state``, and by ``base`` when the query includes one. An omitted
    base is every base. The list omits ``mergeable`` the way GitHub's list
    endpoint does; ``GET /pulls/{n}`` returns it.
    """

    def __init__(
        self,
        *,
        issues: Optional[list[Issue]] = None,
        labels: Optional[Sequence[str]] = None,
        pull_requests: Optional[list[PullRequest]] = None,
        repo_error: str = "",
        issue_error: str = "",
        close_error: str = "",
        branches: Optional[Sequence[str]] = None,
        branch_error: str = "",
        default_branch: str = "main",
    ) -> None:
        self.issues: list[Issue] = list(issues or [])
        self.labels: list[str] = list(
            labels if labels is not None else DEFAULT_REPO_LABELS
        )
        self.pull_requests: list[PullRequest] = list(pull_requests or [])
        self.branches: list[str] = list(branches or [])
        self.repo_error = repo_error
        self.issue_error = issue_error
        self.close_error = close_error
        self.branch_error = branch_error
        self.default_branch = str(default_branch or "")
        # ``(ref, path) -> text``. An empty ref is the default branch.
        self.files: dict[tuple[str, str], str] = {}
        self.pull_view_errors: dict[int, str] = {}
        self.calls: list[tuple[str, str, dict[str, Any], Any]] = []
        self.comments: dict[int, list[str]] = {}
        # When set, responses carry this ETag. A repeat with the same
        # If-None-Match is a 304. ``rate_limited`` fails branch and pull lists.
        self.etag = ""
        self.rate_limited = False
        self.matches: list[tuple[str, str]] = []

    def add_issue(
        self,
        number: int,
        title: str,
        body: str = "",
        *,
        labels: Optional[Sequence[str]] = None,
        state: str = "open",
    ) -> Issue:
        issue = Issue(
            number=number,
            title=title,
            body=body,
            labels=tuple(labels) if labels is not None else (LABEL_AGENT_READY,),
            state=state,
        )
        self.issues.append(issue)
        return issue

    def add_merge_success(
        self,
        number: int,
        title: str = "",
        pr_url: str = "",
        *,
        branch: str = "",
        base: str = "dev",
    ) -> PullRequest:
        """Register an open PR GitHub marks mergeable."""
        return self.add_pull_request(
            number,
            head=branch or None,
            base=base,
            url=pr_url,
            title=title,
            mergeable=True,
        )

    def add_merge_fail(
        self,
        number: int,
        title: str = "",
        pr_url: str = "",
        *,
        branch: str = "",
        base: str = "dev",
    ) -> PullRequest:
        """Register an open PR GitHub marks conflicting."""
        return self.add_pull_request(
            number,
            head=branch or None,
            base=base,
            url=pr_url,
            title=title,
            mergeable=False,
        )

    def add_pull_request(
        self,
        number: int,
        *,
        head: Optional[str] = None,
        base: str = "dev",
        url: str = "",
        title: str = "",
        state: str = "open",
        mergeable: Optional[bool] = None,
        body: str = "",
    ) -> PullRequest:
        n = int(number)
        pr = PullRequest(
            number=n,
            head=f"pr-{n}" if head is None else head,
            base=base,
            url=url or f"https://github.com/acme/widgets/pull/{n}",
            title=title or f"PR #{n}",
            state=state,
            sha=f"sha-{n}",
            mergeable=mergeable,
            body=body,
        )
        self.pull_requests = [p for p in self.pull_requests if p.number != pr.number]
        self.pull_requests.append(pr)
        return pr

    def add_file(self, path: str, text: str, *, ref: str = "") -> None:
        """Store a contents-API file. An empty ``ref`` is the default branch."""
        self.files[(str(ref or ""), str(path or "").lstrip("/"))] = str(text)

    @property
    def repo_views(self) -> int:
        return sum(
            1
            for method, path, _query, _body in self.calls
            if method == "GET" and re.fullmatch(r"/repos/[^/]+/[^/]+", path)
        )

    @property
    def issue_lists(self) -> int:
        return sum(
            1
            for method, path, _query, _body in self.calls
            if method == "GET" and path.endswith("/issues")
        )

    @property
    def issue_closes(self) -> int:
        return sum(
            1
            for method, path, _query, body in self.calls
            if method == "PATCH"
            and re.search(r"/issues/\d+$", path)
            and isinstance(body, dict)
            and body.get("state") == "closed"
        )

    @property
    def pr_closes(self) -> int:
        return sum(
            1
            for method, path, _query, body in self.calls
            if method == "PATCH"
            and re.search(r"/pulls/\d+$", path)
            and isinstance(body, dict)
            and body.get("state") == "closed"
        )

    @property
    def branch_lists(self) -> int:
        return sum(
            1
            for method, path, _query, _body in self.calls
            if method == "GET" and path.endswith("/branches")
        )

    @property
    def label_lists(self) -> int:
        return sum(
            1
            for method, path, _query, _body in self.calls
            if method == "GET"
            and path.endswith("/labels")
            and "/issues/" not in path
        )

    @property
    def pr_views(self) -> int:
        return sum(
            1
            for method, path, _query, _body in self.calls
            if method == "GET" and re.search(r"/pulls/\d+$", path)
        )

    @property
    def pr_lists(self) -> int:
        return sum(
            1
            for method, path, _query, _body in self.calls
            if method == "GET" and path.endswith("/pulls")
        )

    def _pr_sha(self, pr: PullRequest) -> str:
        return pr.sha or f"sha-{pr.number}"

    def __call__(
        self,
        method: str,
        path: str,
        *,
        query: Optional[Mapping[str, Any]] = None,
        body: Any = None,
        **_extra: Any,
    ) -> tuple[bool, Any, str]:
        method = (method or "GET").upper()
        query = dict(query or {})
        match = str(_extra.get("if_none_match") or "")
        self.calls.append((method, path, query, body))
        if match:
            self.matches.append((path, match))
        if (
            self.rate_limited
            and method == "GET"
            and (path.endswith("/branches") or path.endswith("/pulls"))
        ):
            from samdesk_contracts.human_gate import GitHubResult

            return GitHubResult(
                (False, None, "HTTP 403: Rate limit exceeded"),
                rate_limited=True,
            )
        if self.etag and match == self.etag:
            from samdesk_contracts.human_gate import GitHubResult

            return GitHubResult((True, None, ""), etag=self.etag, not_modified=True)
        parts = [p for p in path.split("/") if p]
        if len(parts) < 3 or parts[0] != "repos":
            return (
                False,
                None,
                f"FakeGh received an unexpected invocation: {method} {path}",
            )
        rest = parts[3:]
        result = self._dispatch(method, rest, query, body)
        if not self.etag:
            return result
        from samdesk_contracts.human_gate import GitHubResult

        ok, payload, err = result
        return GitHubResult((ok, payload, err), etag=self.etag if ok else "")

    def _dispatch(
        self,
        method: str,
        rest: list[str],
        query: dict[str, Any],
        body: Any,
    ) -> tuple[bool, Any, str]:
        if method == "GET" and rest == []:
            if self.repo_error:
                return False, None, self.repo_error
            return (
                True,
                {
                    "nameWithOwner": "acme/widgets",
                    "default_branch": self.default_branch,
                },
                "",
            )
        if rest == ["branches"] and method == "GET":
            return self._list_branches(query)
        if rest and rest[0] == "contents" and method == "GET":
            return self._contents(rest[1:], query)
        if rest == ["labels"]:
            return self._labels(method, body)
        if rest == ["issues"]:
            return self._list_issues(query)
        if len(rest) >= 2 and rest[0] == "issues":
            return self._issue_item(method, rest, body)
        if rest == ["pulls"]:
            return self._list_pulls(query)
        if len(rest) == 2 and rest[0] == "pulls":
            return self._pull_item(method, rest[1], body)
        return (
            False,
            None,
            f"FakeGh received an unexpected invocation: {method} /{'/'.join(['repos', '...'] + rest)}",
        )

    def _files_at(self, ref: str) -> dict[str, str]:
        wanted = ref or self.default_branch
        found: dict[str, str] = {}
        for (stored, path), text in self.files.items():
            branch = stored or self.default_branch
            if branch == wanted:
                found[path] = text
        return found

    def _contents(self, segments: list[str], query: dict[str, Any]) -> tuple[bool, Any, str]:
        """Directory listing or one file, the way ``GET /repos/.../contents`` does."""
        if self.repo_error:
            return False, None, self.repo_error
        path = "/".join(unquote(segment) for segment in segments if segment)
        files = self._files_at(str(query.get("ref") or ""))
        if path in files:
            text = files[path]
            encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
            return (
                True,
                {
                    "type": "file",
                    "name": path.rsplit("/", 1)[-1],
                    "path": path,
                    "encoding": "base64",
                    "content": encoded,
                    "size": len(text.encode("utf-8")),
                },
                "",
            )
        prefix = f"{path}/" if path else ""
        children: dict[str, str] = {}
        for file_path in files:
            if path and not file_path.startswith(prefix):
                continue
            if not path and "/" not in file_path and file_path:
                children.setdefault(file_path, "file")
                continue
            rest = file_path[len(prefix) :] if path else file_path
            if not rest:
                continue
            head, _slash, tail = rest.partition("/")
            if not head:
                continue
            children[head] = "dir" if tail else children.get(head, "file")
        if not children:
            return False, None, "HTTP 404: Not Found"
        payload = [
            {
                "type": kind,
                "name": name,
                "path": f"{path}/{name}" if path else name,
            }
            for name, kind in sorted(children.items())
        ]
        return True, payload, ""

    def _list_branches(self, query: dict[str, Any]) -> tuple[bool, Any, str]:
        if self.branch_error:
            return False, None, self.branch_error
        if self.repo_error:
            return False, None, self.repo_error
        try:
            per_page = int(query.get("per_page") or len(self.branches) or 1)
            page = int(query.get("page") or 1)
        except (TypeError, ValueError):
            per_page, page = 100, 1
        per_page = max(1, per_page)
        page = max(1, page)
        start = (page - 1) * per_page
        chunk = self.branches[start : start + per_page]
        return True, [{"name": name} for name in chunk], ""

    def _labels(self, method: str, body: Any) -> tuple[bool, Any, str]:
        if method == "GET":
            if self.repo_error:
                return False, None, self.repo_error
            return True, [{"name": name} for name in self.labels], ""
        if method == "POST":
            name = ""
            if isinstance(body, dict):
                name = str(body.get("name") or "")
            if name and name not in self.labels:
                self.labels.append(name)
            return True, {"name": name} if name else None, ""
        return False, None, f"FakeGh labels does not handle {method}"

    def _list_issues(self, query: dict[str, Any]) -> tuple[bool, Any, str]:
        if self.issue_error:
            return False, None, self.issue_error
        label = str(query.get("labels") or "")
        state = str(query.get("state") or "open")
        payload = [
            {
                "number": issue.number,
                "title": issue.title,
                "body": issue.body,
                "html_url": f"https://github.com/acme/widgets/issues/{issue.number}",
            }
            for issue in self.issues
            if (not label or label in issue.labels) and issue.state == state
        ]
        return True, payload, ""

    def _issue_item(
        self, method: str, rest: list[str], body: Any
    ) -> tuple[bool, Any, str]:
        try:
            number = int(rest[1])
        except (IndexError, ValueError):
            return False, None, "FakeGh issue call needs a number"
        if method == "GET" and rest[2:] == []:
            return self._view_issue(number)
        if method == "GET" and rest[2:] == ["comments"]:
            return self._list_comments(number)
        if method == "POST" and rest[2:] == ["comments"]:
            return self._add_comment(number, body)
        if method == "PATCH" and rest[2:] == []:
            if self.close_error and isinstance(body, dict) and body.get("state") == "closed":
                return False, None, self.close_error
            for issue in self.issues:
                if issue.number != number:
                    continue
                if isinstance(body, dict) and body.get("state"):
                    issue.state = str(body["state"])
                if isinstance(body, dict) and body.get("state_reason"):
                    issue.state_reason = str(body["state_reason"])
                return True, {"number": number, "state": issue.state}, ""
            return False, None, f"Issue #{number} not found"
        if rest[2:] == ["labels"] and method == "POST":
            add_labels: list[str] = []
            if isinstance(body, dict):
                raw = body.get("labels") or []
                if isinstance(raw, list):
                    add_labels = [str(item) for item in raw if item]
            return self._add_issue_labels(number, add_labels)
        if len(rest) >= 4 and rest[2] == "labels" and method == "DELETE":
            return self._remove_issue_label(number, unquote(rest[3]))
        return False, None, f"FakeGh received an unexpected issue call: {method} {rest}"

    def _add_issue_labels(
        self, number: int, add_labels: list[str]
    ) -> tuple[bool, Any, str]:
        for issue in self.issues:
            if issue.number != number:
                continue
            labels = list(issue.labels)
            for name in add_labels:
                if name not in labels:
                    labels.append(name)
                if name not in self.labels:
                    self.labels.append(name)
            issue.labels = tuple(labels)
            return True, [{"name": name} for name in issue.labels], ""
        return False, None, f"Issue #{number} not found"

    def _remove_issue_label(
        self, number: int, name: str
    ) -> tuple[bool, Any, str]:
        for issue in self.issues:
            if issue.number != number:
                continue
            issue.labels = tuple(label for label in issue.labels if label != name)
            return True, None, ""
        return False, None, f"Issue #{number} not found"

    def _list_pulls(self, query: dict[str, Any]) -> tuple[bool, Any, str]:
        if self.issue_error:
            return False, None, self.issue_error
        raw_base = query.get("base")
        base = "" if raw_base in (None, "") else str(raw_base)
        state = str(query.get("state") or "open")
        payload = [
            {
                "number": pr.number,
                "title": pr.title,
                "html_url": pr.url,
                "head": {"ref": pr.head, "sha": self._pr_sha(pr)},
                "base": {"ref": pr.base},
                "body": pr.body,
            }
            for pr in self.pull_requests
            if (not base or pr.base == base) and pr.state == state
        ]
        return True, payload, ""

    def _view_issue(self, number: int) -> tuple[bool, Any, str]:
        for issue in self.issues:
            if issue.number == number:
                return (
                    True,
                    {
                        "number": number,
                        "title": issue.title,
                        "body": issue.body,
                        "state": issue.state,
                    },
                    "",
                )
        for pr in self.pull_requests:
            if pr.number == number:
                return (
                    True,
                    {
                        "number": number,
                        "title": pr.title,
                        "pull_request": {"html_url": pr.url},
                    },
                    "",
                )
        return False, None, f"Issue #{number} not found"

    def _list_comments(self, number: int) -> tuple[bool, Any, str]:
        if not any(issue.number == number for issue in self.issues):
            return False, None, f"Issue #{number} not found"
        return True, [{"body": text} for text in self.comments.get(number, [])], ""

    def _add_comment(self, number: int, body: Any) -> tuple[bool, Any, str]:
        if not any(issue.number == number for issue in self.issues):
            return False, None, f"Issue #{number} not found"
        text = ""
        if isinstance(body, dict):
            text = str(body.get("body") or "")
        self.comments.setdefault(number, []).append(text)
        return True, {"body": text}, ""

    def _pull_item(self, method: str, raw_number: str, body: Any) -> tuple[bool, Any, str]:
        try:
            number = int(raw_number)
        except ValueError:
            return False, None, "FakeGh pr view needs a number"
        if method == "GET":
            return self._view_pull(raw_number)
        if method == "PATCH":
            for pr in self.pull_requests:
                if pr.number != number:
                    continue
                if isinstance(body, dict) and "body" in body:
                    pr.body = str(body.get("body") or "")
                if isinstance(body, dict) and body.get("state"):
                    pr.state = str(body["state"])
                return True, {"number": number, "state": pr.state, "body": pr.body}, ""
            return False, None, f"PR #{number} not found"
        return False, None, f"FakeGh received an unexpected pull call: {method}"

    def _view_pull(self, raw_number: str) -> tuple[bool, Any, str]:
        try:
            number = int(raw_number)
        except ValueError:
            return False, None, "FakeGh pr view needs a number"
        err = self.pull_view_errors.get(number, "")
        if err:
            return False, None, err
        for pr in self.pull_requests:
            if pr.number == number:
                return (
                    True,
                    {
                        "html_url": pr.url,
                        "head": {"ref": pr.head, "sha": self._pr_sha(pr)},
                        "base": {"ref": pr.base},
                        "title": pr.title,
                        "body": pr.body,
                        "mergeable": pr.mergeable,
                    },
                    "",
                )
        return False, None, f"PR #{number} not found"

    @contextlib.contextmanager
    def install(
        self, module: Any, attribute: str = "github_request"
    ) -> Iterator["FakeGh"]:
        """Swap ``module.github_request`` for this fake for the duration of the block."""
        original = getattr(module, attribute)
        setattr(module, attribute, self)
        try:
            yield self
        finally:
            setattr(module, attribute, original)


class FakeCloudFactory:
    """``bc-`` ids and a canned PR URL instead of a Cursor-hosted VM.

    Models both failure modes a factory has to keep apart: ``startup_error``
    raises before an agent id exists, while ``run_error`` produces a real agent
    that finishes badly. The completing poll returns ``running`` with that URL
    in ``result`` — not SamDesk ``finished``. After ``cancel()``, polls report
    ``cancelled``.
    """

    def __init__(
        self,
        *,
        pr_url_template: str = "https://github.com/acme/widgets/pull/{n}",
        startup_error: str = "",
        run_error: str = "",
        retryable: bool = False,
        polls_before_finish: int = 1,
    ) -> None:
        self.pr_url_template = pr_url_template
        self.startup_error = startup_error
        self.run_error = run_error
        self.retryable = retryable
        self.polls_before_finish = max(0, int(polls_before_finish))
        self.launches: list[dict[str, Any]] = []
        self.cancelled: list[str] = []
        self._polls: dict[str, int] = {}
        self._seq = 0

    def launch(self, order: Any) -> RunHandle:
        if self.startup_error:
            raise AgentStartupError(self.startup_error, retryable=self.retryable)
        self._seq += 1
        agent_id = f"{cloud_wire.CLOUD_AGENT_ID_PREFIX}fake{self._seq:03d}"
        self.launches.append(
            {
                "agent_id": agent_id,
                "repo_url": str(order["repo_url"]),
                "instructions": str(order["instructions"]),
                "title": str(order["title"]),
                "model": str(order.get("model") or ""),
                "auto_pr": bool(order.get("auto_pr", True)),
                "ref": str(order.get("ref") or ""),
                "machine": str(order.get("machine") or ""),
            }
        )
        return RunHandle(run_key=agent_id, run_id=f"run_{self._seq:03d}")

    def poll(self, run_key: str) -> RunStatus:
        seen = self._polls.get(run_key, 0) + 1
        self._polls[run_key] = seen
        if run_key in self.cancelled:
            return RunStatus(status=factory_wire.STATUS_CANCELLED)
        if seen <= self.polls_before_finish:
            return RunStatus(status=factory_wire.STATUS_RUNNING)
        if self.run_error:
            return RunStatus(status=factory_wire.STATUS_ERROR, detail=self.run_error)
        index = run_key.rsplit("fake", 1)[-1].lstrip("0") or "1"
        return RunStatus(
            status=factory_wire.STATUS_RUNNING,
            result=self.pr_url_template.format(n=index),
        )

    def cancel(self, run_key: str) -> None:
        self.cancelled.append(run_key)
