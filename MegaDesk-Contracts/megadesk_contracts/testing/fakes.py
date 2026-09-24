"""Stand-ins for the parts of the chain that are not the seam under test.

``FakeGh`` removes GitHub (network, auth, rate limits) from the human gates' and
PRManager's poll loops by standing in for ``github_request``. ``FakeCloudFactory``
returns ``bc-`` agent ids and a canned PR URL instead of a Cursor-hosted VM,
including both failure modes a factory must separate. It implements
``megadesk_contracts.factory.AgentFactory``.
"""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass
from typing import Any, Iterator, Mapping, Optional, Sequence
from urllib.parse import unquote

from megadesk_contracts.agent_errors import AgentStartupError
from megadesk_contracts.factory import RunHandle, RunStatus
from megadesk_contracts.wire import cloud as cloud_wire
from megadesk_contracts.wire import factory as factory_wire

from megadesk_contracts.human_gate import (
    LABEL_AGENT_READY,
    MERGE_CHECK_CONTEXT,
    MERGE_CHECK_FAILURE,
    MERGE_CHECK_SUCCESS,
)

DEFAULT_REPO_LABELS = (LABEL_AGENT_READY,)


@dataclass
class Issue:
    number: int
    title: str
    body: str = ""
    labels: tuple[str, ...] = (LABEL_AGENT_READY,)
    state: str = "open"


@dataclass
class PullRequest:
    """What GitHub REST ``/pulls`` and check-runs know about a PR."""

    number: int
    head: str
    base: str = "dev"
    url: str = ""
    title: str = ""
    state: str = "open"
    merge_check: str = ""
    sha: str = ""
    mergeable: Optional[bool] = None


class FakeGh:
    """Canned GitHub REST stand-in for the human gates and PRManager.

    Answers the REST paths ``github_request`` uses: repo GET, labels, issues,
    issue label add/remove, pulls, and commit check-runs. Fails loudly on
    anything else so a changed path surfaces as a test failure rather than a
    hang. Issue lists filter by ``labels`` / ``state`` the way GitHub does;
    pull lists filter by ``base`` / ``state`` and omit ``mergeable`` the way
    GitHub's list endpoint does; ``GET /pulls/{n}`` returns it. Check-runs
    return a ``mergeable`` conclusion matching merge-check.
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
    ) -> None:
        self.issues: list[Issue] = list(issues or [])
        self.labels: list[str] = list(
            labels if labels is not None else DEFAULT_REPO_LABELS
        )
        self.pull_requests: list[PullRequest] = list(pull_requests or [])
        self.repo_error = repo_error
        self.issue_error = issue_error
        self.close_error = close_error
        self.calls: list[tuple[str, str, dict[str, Any], Any]] = []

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
        """Register an open PR whose ``mergeable`` status succeeded."""
        return self.add_pull_request(
            number,
            head=branch or None,
            base=base,
            url=pr_url,
            title=title,
            merge_check=MERGE_CHECK_SUCCESS,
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
        """Register an open PR whose ``mergeable`` status failed."""
        return self.add_pull_request(
            number,
            head=branch or None,
            base=base,
            url=pr_url,
            title=title,
            merge_check=MERGE_CHECK_FAILURE,
        )

    def add_pull_request(
        self,
        number: int,
        *,
        head: Optional[str] = None,
        base: str = "dev",
        url: str = "",
        title: str = "",
        merge_check: str = "",
        state: str = "open",
        mergeable: Optional[bool] = None,
    ) -> PullRequest:
        n = int(number)
        pr = PullRequest(
            number=n,
            head=f"pr-{n}" if head is None else head,
            base=base,
            url=url or f"https://github.com/acme/widgets/pull/{n}",
            title=title or f"PR #{n}",
            state=state,
            merge_check=(merge_check or "").strip().lower(),
            sha=f"sha-{n}",
            mergeable=mergeable,
        )
        self.pull_requests = [p for p in self.pull_requests if p.number != pr.number]
        self.pull_requests.append(pr)
        return pr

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

    def _check_runs(self, pr: PullRequest) -> dict[str, Any]:
        state = (pr.merge_check or "").strip().lower()
        if not state:
            return {"total_count": 0, "check_runs": []}
        return {
            "total_count": 1,
            "check_runs": [
                {
                    "name": MERGE_CHECK_CONTEXT,
                    "conclusion": state,
                    "status": "completed",
                    "completed_at": "2026-01-01T00:00:00Z",
                }
            ],
        }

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
        self.calls.append((method, path, query, body))
        parts = [p for p in path.split("/") if p]
        if len(parts) < 3 or parts[0] != "repos":
            return (
                False,
                None,
                f"FakeGh received an unexpected invocation: {method} {path}",
            )
        rest = parts[3:]
        return self._dispatch(method, rest, query, body)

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
            return True, {"nameWithOwner": "acme/widgets"}, ""
        if rest == ["labels"]:
            return self._labels(method, body)
        if rest == ["issues"]:
            return self._list_issues(query)
        if len(rest) >= 2 and rest[0] == "issues":
            return self._issue_item(method, rest, body)
        if rest == ["pulls"]:
            return self._list_pulls(query)
        if len(rest) == 2 and rest[0] == "pulls":
            return self._view_pull(rest[1])
        if len(rest) == 3 and rest[0] == "commits" and rest[2] == "check-runs":
            return self._list_check_runs(rest[1], query)
        return (
            False,
            None,
            f"FakeGh received an unexpected invocation: {method} /{'/'.join(['repos', '...'] + rest)}",
        )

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
            {"number": issue.number, "title": issue.title, "body": issue.body}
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
        if method == "PATCH":
            if self.close_error and isinstance(body, dict) and body.get("state") == "closed":
                return False, None, self.close_error
            for issue in self.issues:
                if issue.number != number:
                    continue
                if isinstance(body, dict) and body.get("state"):
                    issue.state = str(body["state"])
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
        base = str(query.get("base") or "dev")
        state = str(query.get("state") or "open")
        payload = [
            {
                "number": pr.number,
                "title": pr.title,
                "html_url": pr.url,
                "head": {"ref": pr.head, "sha": self._pr_sha(pr)},
                "base": {"ref": pr.base},
            }
            for pr in self.pull_requests
            if pr.base == base and pr.state == state
        ]
        return True, payload, ""

    def _view_pull(self, raw_number: str) -> tuple[bool, Any, str]:
        try:
            number = int(raw_number)
        except ValueError:
            return False, None, "FakeGh pr view needs a number"
        for pr in self.pull_requests:
            if pr.number == number:
                return (
                    True,
                    {
                        "html_url": pr.url,
                        "head": {"ref": pr.head, "sha": self._pr_sha(pr)},
                        "base": {"ref": pr.base},
                        "title": pr.title,
                        "mergeable": pr.mergeable,
                    },
                    "",
                )
        return False, None, f"PR #{number} not found"

    def _list_check_runs(
        self, sha: str, query: dict[str, Any]
    ) -> tuple[bool, Any, str]:
        if self.issue_error:
            return False, None, self.issue_error
        wanted = str(query.get("check_name") or "")
        for pr in self.pull_requests:
            if self._pr_sha(pr) != sha:
                continue
            payload = self._check_runs(pr)
            if wanted and wanted != MERGE_CHECK_CONTEXT:
                return True, {"total_count": 0, "check_runs": []}, ""
            return True, payload, ""
        return True, {"total_count": 0, "check_runs": []}, ""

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
    in ``result`` — not MegaDesk ``finished``. After ``cancel()``, polls report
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
