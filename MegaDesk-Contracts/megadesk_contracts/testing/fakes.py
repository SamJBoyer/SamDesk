"""Stand-ins for the parts of the chain that are not the seam under test.

``FakeGh`` removes GitHub (network, auth, rate limits) from the human gates' and
PRManager's poll loops. ``FakeCloudFactory`` returns ``bc-`` agent ids and a
canned PR URL instead of a Cursor-hosted VM, including both failure modes a
factory must separate. It implements ``megadesk_contracts.factory.AgentFactory``.
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass
from typing import Any, Iterator, Optional, Sequence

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
    """What ``gh pr list`` / ``gh pr view`` know about a PR."""

    number: int
    head: str
    base: str = "dev"
    url: str = ""
    title: str = ""
    state: str = "open"
    merge_check: str = ""


def _flag(args: tuple[str, ...], name: str) -> str:
    try:
        index = args.index(name)
    except ValueError:
        return ""
    if index + 1 >= len(args):
        return ""
    return args[index + 1]


class FakeGh:
    """Canned replacement for ``run_gh`` on the human gates and PRManager.

    Answers ``gh repo view``, ``gh label list``, ``gh label create``,
    ``gh issue list --label …``, ``gh issue edit``, ``gh issue close``,
    ``gh pr list`` and ``gh pr view``, and fails loudly on anything else so a
    changed argv surfaces as a test failure rather than a hang. ``issue list``
    filters by ``--label`` and ``--state`` the way the real CLI does; ``pr list``
    filters by ``--base`` / ``--state`` and returns a ``statusCheckRollup``
    matching merge-check's ``mergeable`` check.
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
        self.calls: list[tuple[str, ...]] = []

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
        )
        self.pull_requests = [p for p in self.pull_requests if p.number != pr.number]
        self.pull_requests.append(pr)
        return pr

    @property
    def repo_views(self) -> int:
        return sum(1 for call in self.calls if call[:2] == ("repo", "view"))

    @property
    def issue_lists(self) -> int:
        return sum(1 for call in self.calls if call[:2] == ("issue", "list"))

    @property
    def issue_closes(self) -> int:
        return sum(1 for call in self.calls if call[:2] == ("issue", "close"))

    @property
    def label_lists(self) -> int:
        return sum(1 for call in self.calls if call[:2] == ("label", "list"))

    @property
    def pr_views(self) -> int:
        return sum(1 for call in self.calls if call[:2] == ("pr", "view"))

    @property
    def pr_lists(self) -> int:
        return sum(1 for call in self.calls if call[:2] == ("pr", "list"))

    def _status_rollup(self, pr: PullRequest) -> list[dict[str, Any]]:
        state = (pr.merge_check or "").strip().upper()
        if not state:
            return []
        return [
            {
                "__typename": "CheckRun",
                "name": MERGE_CHECK_CONTEXT,
                "conclusion": state,
                "status": "COMPLETED",
                "completedAt": "2026-01-01T00:00:00Z",
            }
        ]

    def __call__(self, *args: str) -> tuple[bool, str, str]:
        self.calls.append(tuple(args))
        if args[:2] == ("repo", "view"):
            if self.repo_error:
                return False, "", self.repo_error
            slug = args[2] if len(args) > 2 else ""
            return True, json.dumps({"nameWithOwner": slug}), ""
        if args[:2] == ("label", "list"):
            if self.repo_error:
                return False, "", self.repo_error
            return True, json.dumps([{"name": name} for name in self.labels]), ""
        if args[:2] == ("label", "create"):
            name = args[2] if len(args) > 2 else ""
            if name and name not in self.labels:
                self.labels.append(name)
            return True, "", ""
        if args[:2] == ("pr", "list"):
            if self.issue_error:
                return False, "", self.issue_error
            base = _flag(args, "--base") or "dev"
            state = _flag(args, "--state") or "open"
            payload = [
                {
                    "number": pr.number,
                    "title": pr.title,
                    "url": pr.url,
                    "headRefName": pr.head,
                    "baseRefName": pr.base,
                    "statusCheckRollup": self._status_rollup(pr),
                }
                for pr in self.pull_requests
                if pr.base == base and pr.state == state
            ]
            return True, json.dumps(payload), ""
        if args[:2] == ("pr", "view"):
            try:
                number = int(args[2])
            except (IndexError, ValueError):
                return False, "", "FakeGh pr view needs a number"
            for pr in self.pull_requests:
                if pr.number == number:
                    return (
                        True,
                        json.dumps(
                            {
                                "url": pr.url,
                                "headRefName": pr.head,
                                "baseRefName": pr.base,
                                "title": pr.title,
                                "statusCheckRollup": self._status_rollup(pr),
                            }
                        ),
                        "",
                    )
            return False, "", f"PR #{number} not found"
        if args[:2] == ("issue", "list"):
            if self.issue_error:
                return False, "", self.issue_error
            label = _flag(args, "--label")
            state = _flag(args, "--state") or "open"
            payload = [
                {"number": i.number, "title": i.title, "body": i.body}
                for i in self.issues
                if (not label or label in i.labels) and i.state == state
            ]
            return True, json.dumps(payload), ""
        if args[:2] == ("issue", "edit"):
            try:
                number = int(args[2])
            except (IndexError, ValueError):
                return False, "", "FakeGh issue edit needs a number"
            add = _flag(args, "--add-label")
            remove = _flag(args, "--remove-label")
            for issue in self.issues:
                if issue.number != number:
                    continue
                labels = [label for label in issue.labels if label != remove]
                if add and add not in labels:
                    labels.append(add)
                issue.labels = tuple(labels)
                if add and add not in self.labels:
                    self.labels.append(add)
                return True, "", ""
            return False, "", f"Issue #{number} not found"
        if args[:2] == ("issue", "close"):
            if self.close_error:
                return False, "", self.close_error
            try:
                number = int(args[2])
            except (IndexError, ValueError):
                return False, "", "FakeGh issue close needs a number"
            for issue in self.issues:
                if issue.number == number:
                    issue.state = "closed"
                    return True, "", ""
            return False, "", f"Issue #{number} not found"
        return False, "", f"FakeGh received an unexpected invocation: gh {' '.join(args)}"

    @contextlib.contextmanager
    def install(self, module: Any, attribute: str = "run_gh") -> Iterator["FakeGh"]:
        """Swap ``module.run_gh`` for this fake for the duration of the block."""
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
