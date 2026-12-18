"""Claude Code as an AgentFactory: a client of the agent-host runner.

The three verbs of ``samdesk_contracts.factory`` answered with files:

* ``launch`` checks the repository on GitHub (REST), writes one job file to
  ``agent-control/jobs/`` and returns. It runs no git and no ``claude``: the
  agent runs in the agent-host container (``source/agent_host/``), which has no
  network path to this one.
* ``poll`` reads the runner's ``runs/<order_id>/state.json`` and tails its
  ``events.jsonl`` into the trace. When the run is over it asks **GitHub** what
  it produced: the pull request on the run's branch (or, for a fix, whether the
  branch moved). Nothing is read from a path an agent can write.
* ``cancel`` writes ``cancel/<order_id>`` and returns only once the runner has
  confirmed that every process of the run's user is gone.

Rules this keeps:

* **The subscription, not the API.** The agent-host child environment holds the
  OAuth token and ``GH_TOKEN`` only; this process never has the OAuth token.
* **Never launch twice.** A job file, a claimed job or a run record means the order
  was launched, and no second job is ever written for it. A run that ended without
  a ``result`` is an ``error``, never a relaunch (a second launch could open a
  second pull request).
* **Look before an error verdict.** Before any ``error`` (timeout, a restart of
  agent-host, no ``result``, a crash) the pull request is looked up on GitHub; if
  one exists the order is ``finished`` with it, so a re-offer cannot open a duplicate.
* **Nothing slow on the manager loop.** Every GitHub call has a short timeout,
  pictures are resolved under a 10 s budget (a plain URL is fetched by the runner),
  events are read in bounded chunks, and ``cancel`` waits a few seconds at most.
"""

from __future__ import annotations

import base64
import concurrent.futures
import json
import logging
import time
import urllib.request
import uuid
from typing import Any, Callable, Mapping, Optional
from urllib.parse import quote, urlparse

from samdesk_contracts import (
    AgentRunError,
    AgentStartupError,
    RunHandle,
    RunStatus,
    get_secret,
)
from samdesk_contracts.human_gate import (
    github_request,
    parse_github_repo,
    resolve_issue_pictures,
)
from samdesk_contracts.trace import TraceFile
from samdesk_contracts.wire import claude_code as wire
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire._fields import parse_pictures
from samdesk_contracts.wire.factory import (
    DEFAULT_ANTHROPIC_MODEL,
    DEFAULT_MODEL,
    ModelProviderError,
    model_for_provider,
)

from CloudFactoryManager.runtime import (
    BASE_BRANCH_CANDIDATES,
    choose_base_branch,
    prompt_for,
)
from ClaudeCodeManager import stream
from ClaudeCodeManager.control import AgentControl, ORDER_ID, TERMINAL, agent_text, clip

DEFAULT_MAX_TURNS = 200
DEFAULT_RUN_TIMEOUT_MIN = 60.0
# ``cancel`` waits this long for the runner to confirm, then raises (the manager retries).
CANCEL_WAIT_SEC = 4.0
PICTURE_BUDGET_SEC = 10.0
PICTURE_FETCH_SEC = 6.0
MAX_PICTURES = 4
PICTURE_MAX_BYTES = 5 * 1024 * 1024
# Events folded into the trace per ``poll``: a flood is read over several polls.
DRAIN_ROUNDS = 4
# Trace records written for one run. A run (or an agent writing into its own stdout)
# cannot fill the trace stream: past this one ``error`` record says so and the rest is
# read (the offset moves on) but not traced.
MAX_TRACE_RECORDS = 4000

CLAUDE_PROMPT = """{task}

Workspace: you are in a clone of {repo_url} on the branch `{branch}`{base_note}.
Work only inside {workspace}. Do not touch other branches.

When the work is done:
1. Commit it on `{branch}` with a message that says what changed and why.
2. Push it with `git push -u origin {branch}`.
{finish}
"""

NEW_FINISH = """3. Open the pull request with `gh pr create --base {base} --head {branch} --title "$(cat {home}/pr-title.txt)" --body-file {home}/pr-body.md`.
   {home}/pr-body.md already holds the line `Closes #{issue}`: put a short summary of what changed above it, and keep that line exactly once.
4. End your final message with the pull request URL on its own line."""

NEW_FINISH_NO_ISSUE = """3. Open the pull request with `gh pr create --base {base} --head {branch} --title "$(cat {home}/pr-title.txt)" --body-file {home}/pr-body.md`.
4. End your final message with the pull request URL on its own line."""

FIX_FINISH = """3. This branch already has a pull request. Push to `{branch}` only. Do not open a new pull request and do not change the existing one's base.
4. End your final message with the pull request URL on its own line{url_note}."""


def run_key_for(order_id: str) -> str:
    return wire.run_key_for_order(order_id)


def is_fix_order(order: Mapping[str, Any]) -> bool:
    """A fix on an existing branch, which never opens a pull request.

    ``fixes_pr`` says so outright. Otherwise a ``ref`` that is not one of the
    base heads is a branch to continue (Merge Resolver sets it to a pull's head).
    """
    if str(order.get(work_wire.FIXES_PR_FIELD) or "").strip().lstrip("#"):
        return True
    ref = str(order.get("ref") or "").strip()
    return bool(ref) and ref not in BASE_BRANCH_CANDIDATES


def branch_name(order: Mapping[str, Any]) -> str:
    """``samdesk/issue-<n>-<first 8 of the order id>`` for a new order."""
    short = "".join(ch for ch in str(order["order_id"]) if ch.isalnum())[:8] or "order"
    issue = str(order.get("issue") or "").strip().lstrip("#")
    if issue.isdigit():
        return f"samdesk/issue-{issue}-{short}"
    return f"samdesk/order-{short}"


def _fetch_picture(url: str) -> tuple[bytes, str]:
    """A signed private-user-images URL, with a short timeout (the stock one is 15 s)."""
    from samdesk_contracts.human_gate import _PRIVATE_IMAGE_HOST

    parsed = urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != _PRIVATE_IMAGE_HOST:
        raise ValueError("refusing image host")
    request = urllib.request.Request(url, headers={"User-Agent": "SamDesk"})
    with urllib.request.urlopen(request, timeout=PICTURE_FETCH_SEC) as response:  # noqa: S310
        mime = str(response.headers.get_content_type() or "")
        data = response.read(PICTURE_MAX_BYTES + 1)
    if len(data) > PICTURE_MAX_BYTES:
        raise ValueError("image too large")
    return data, mime


class ClaudeCodeFactory:
    """Launch and follow Claude Code runs on agent-host. Implements ``AgentFactory``."""

    log_name = "ClaudeCodeFactory.runtime"

    def __init__(
        self,
        *,
        control: Optional[AgentControl] = None,
        max_turns: int = DEFAULT_MAX_TURNS,
        run_timeout_min: float = DEFAULT_RUN_TIMEOUT_MIN,
        github: Optional[Callable[..., Any]] = None,
        trace_client: Any = None,
        cancel_wait: float = CANCEL_WAIT_SEC,
        picture_fetch: Optional[Callable[[str], tuple[bytes, str]]] = None,
    ) -> None:
        self.log = logging.getLogger(self.log_name)
        self.control = control or AgentControl()
        self.max_turns = int(max_turns)
        self.run_timeout_min = float(run_timeout_min)
        self._github = github or github_request
        self._trace_client = trace_client
        self.cancel_wait = float(cancel_wait)
        self._picture_fetch = picture_fetch or _fetch_picture
        self._on_agent: Optional[Callable[[str, str], None]] = None
        self._load: Optional[Callable[[str], Mapping[str, str]]] = None
        self._save: Optional[Callable[[str, Mapping[str, str]], None]] = None
        # Per run, forgotten once the run settles (they are rebuilt from the store).
        self._traces: dict[str, TraceFile] = {}
        self._progress: dict[str, dict[str, Any]] = {}
        self._warned: set[str] = set()

    # --- manager hooks ---

    def bind_on_agent(self, callback: Optional[Callable[[str, str], None]]) -> None:
        """The manager's registry write, called before the job is written."""
        self._on_agent = callback

    def bind_store(
        self,
        load: Optional[Callable[[str], Mapping[str, str]]],
        save: Optional[Callable[[str, Mapping[str, str]], None]],
    ) -> None:
        """Where the pid, the events offset and the limit label are remembered (the run hash)."""
        self._load, self._save = load, save

    def _notify_agent(self, run_key: str, run_id: str) -> None:
        if self._on_agent is not None:
            self._on_agent(run_key, run_id)

    def _remember(self, run_key: str, fields: Mapping[str, str]) -> None:
        if self._save is None:
            return
        try:
            self._save(run_key, fields)
        except Exception:  # noqa: BLE001 - display and offsets only
            self.log.warning("Could not record %s on %s", sorted(fields), run_key, exc_info=True)

    def _recall(self, run_key: str) -> Mapping[str, str]:
        if self._load is None:
            return {}
        try:
            return self._load(run_key) or {}
        except Exception:  # noqa: BLE001
            return {}

    def close(self) -> None:
        """Nothing to close: runs belong to agent-host, not to this object."""

    def _forget(self, run_key: str) -> None:
        self._traces.pop(run_key, None)
        self._progress.pop(run_key, None)
        self._warned.discard(run_key)

    # --- GitHub (the manager's own GH_TOKEN) ---

    def _slug(self, repo_url: str) -> tuple[str, str]:
        parsed = parse_github_repo(repo_url)
        if not parsed:
            raise AgentStartupError(f"{repo_url!r} is not a GitHub repository (https://github.com/<owner>/<repo>)")
        return parsed

    def _branch_sha(self, owner: str, repo: str, name: str) -> Optional[str]:
        """The head sha of a branch, ``None`` when it does not exist. Raises when GitHub cannot say."""
        ok, payload, err = self._github("GET", f"/repos/{owner}/{repo}/branches/{quote(name, safe='/')}")
        if ok and isinstance(payload, dict):
            commit = payload.get("commit")
            sha = str((commit or {}).get("sha") or "") if isinstance(commit, dict) else ""
            return sha or None
        if "404" in str(err):
            return None
        raise AgentStartupError(f"Could not read branch {name!r} of {owner}/{repo}: {err}", retryable=True)

    def _find_pr(self, repo_url: str, branch: str) -> str:
        """The pull request whose head is ``branch``, from GitHub. ``""`` when there is none.

        Raises ``AgentRunError`` when GitHub cannot be asked: the order stays
        running and the next poll asks again, because "no pull request" is never
        concluded from a failed call.
        """
        parsed = parse_github_repo(repo_url)
        if not parsed:
            raise AgentRunError(f"cannot look up pull requests: {repo_url} is not a GitHub repository")
        owner, repo = parsed
        ok, payload, err = self._github(
            "GET",
            f"/repos/{owner}/{repo}/pulls",
            query={"head": f"{owner}:{branch}", "state": "all", "per_page": 30},
        )
        if not ok or not isinstance(payload, list):
            raise AgentRunError(f"Could not look up the pull request for {branch}: {err or 'bad reply'}")
        matching = [
            row
            for row in payload
            if isinstance(row, dict)
            and str((row.get("head") or {}).get("ref") or branch) == branch
            and row.get("html_url")
        ]
        if not matching:
            return ""
        matching.sort(
            key=lambda row: (row.get("state") == "open", str(row.get("created_at") or "")),
            reverse=True,
        )
        return str(matching[0]["html_url"])

    # --- launching ---

    def launch(self, order: Mapping[str, Any]) -> RunHandle:
        """Write one job for one parsed WORK order."""
        order_id = str(order["order_id"])
        if not ORDER_ID.match(order_id):
            raise AgentStartupError(f"order id {order_id[:40]!r} is not a plain id")
        run_key = run_key_for(order_id)
        repo_url = str(order["repo_url"])
        title = " ".join(str(order["title"]).split())
        fix = is_fix_order(order)
        if not get_secret("GH_TOKEN"):
            raise AgentStartupError(
                "GH_TOKEN is not set: the canvas looks up the agent's pull request on GitHub", retryable=True
            )
        model = self._model(order)
        if self.control.launched(order_id):
            # A job, a claimed job or a run exists: it was launched. Never write a second one.
            raise AgentRunError(f"order {order_id} was already launched on agent-host; not launching again")
        if not self.control.runner_alive():
            age = self.control.heartbeat_age()
            raise AgentStartupError(
                "agent-host is not running"
                + (f" (last heartbeat {age:.0f}s ago)" if age is not None else " (no heartbeat)"),
                retryable=True,
            )
        owner, repo = self._slug(repo_url)
        ref = str(order.get("ref") or "").strip()
        if fix:
            if not ref:
                raise AgentStartupError(f"A fix order for {repo_url} names no branch (ref is empty)")
            base_sha = self._branch_sha(owner, repo, ref)
            if not base_sha:
                raise AgentStartupError(f"Branch {ref!r} does not exist on {repo_url}", retryable=True)
            branch = base = ref
        else:
            base, base_sha = self._base_branch(owner, repo, ref, repo_url)
            branch = branch_name(order)
        session_id = str(uuid.uuid4())
        issue = str(order.get("issue") or "").strip().lstrip("#")
        pictures = self._pictures(order, repo_url)
        prompt = self._prompt(order, repo_url=repo_url, branch=branch, base=base, fix=fix, issue=issue,
                              has_pictures=bool(pictures))
        job = {
            "version": 1,
            "order_id": order_id,
            "repo_url": f"https://github.com/{owner}/{repo}",
            "kind": "fix" if fix else "new",
            "base": base,
            "branch": branch,
            "base_sha": base_sha or "",
            "model": model,
            "max_turns": self.max_turns,
            "timeout_min": self.run_timeout_min,
            "session_id": session_id,
            "prompt": prompt,
            "pr_title": title[:200],
            "pr_body": f"Closes #{issue}\n" if (issue.isdigit() and not fix) else "",
            "pictures": pictures,
            # Ours alone (the runner ignores it): what a later poll needs.
            "meta": {
                "graph": str(order.get("graph") or ""),
                "issue": issue,
                "title": title[:200],
                "fixes_pr": str(order.get(work_wire.FIXES_PR_FIELD) or "").strip().lstrip("#"),
            },
        }
        # The registry row first: a crash after the job exists must leave a run to follow.
        self._notify_agent(run_key, "")
        try:
            self.control.write_job(order_id, job)
        except FileExistsError as exc:
            raise AgentRunError(f"order {order_id} was already launched on agent-host: {exc}") from exc
        except OSError as exc:
            raise AgentStartupError(f"could not write the job to agent-control: {exc}", retryable=True) from exc
        self._remember(run_key, {"branch": branch})
        self._notify_agent(run_key, session_id)
        trace = self._open_trace(run_key, job)
        trace.write(
            "run", run_id=session_id, prompt=prompt, pictures=len(pictures), order_id=order_id,
            repo_url=repo_url, title=title, model=model, branch=branch, base=base, fix=fix,
        )
        self.log.info(
            "Queued Claude Code job order=%s model=%s branch=%s base=%s%s",
            order_id, model, branch, base, " (fix)" if fix else "",
        )
        return RunHandle(run_key=run_key, run_id=session_id)

    def _model(self, order: Mapping[str, Any]) -> str:
        chosen = str(order.get("who") or order.get("model") or "").strip()
        if chosen == DEFAULT_MODEL:
            # The WORK default when nothing was chosen. Not a Cursor model pick.
            chosen = ""
        try:
            return model_for_provider(chosen, "anthropic") or DEFAULT_ANTHROPIC_MODEL
        except ModelProviderError as exc:
            raise AgentStartupError(str(exc)) from exc

    def _base_branch(self, owner: str, repo: str, ref: str, repo_url: str) -> tuple[str, str]:
        """``(base, its head sha)``: the order's ref, or the first existing of ``dev, agents, master, main``."""
        if ref:
            sha = self._branch_sha(owner, repo, ref)
            if not sha:
                raise AgentStartupError(f"Branch {ref!r} does not exist on {repo_url}", retryable=True)
            return ref, sha
        found: dict[str, str] = {}
        for name in BASE_BRANCH_CANDIDATES:
            sha = self._branch_sha(owner, repo, name)
            if sha:
                found[name] = sha
                break
        chosen = choose_base_branch(found, repo_url=repo_url)
        self.log.info("Selected base branch %s for %s (priority %s)", chosen, repo_url,
                      " -> ".join(BASE_BRANCH_CANDIDATES))
        return chosen, found[chosen]

    def _pictures(self, order: Mapping[str, Any], repo_url: str) -> list[dict]:
        """Issue pictures for the job. Plain URLs go to the runner; private ones are fetched here, briefly."""
        listed = parse_pictures(order.get("pictures"))[:MAX_PICTURES]
        if not listed:
            return []
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="cc-pictures")
        future = pool.submit(
            resolve_issue_pictures, listed, repo_url=repo_url, issue=str(order.get("issue") or ""),
            api=self._github, download=self._picture_fetch,
        )
        try:
            resolved, dropped = future.result(timeout=PICTURE_BUDGET_SEC)
        except Exception as exc:  # noqa: BLE001 - pictures are context, not the order
            self.log.warning("Omitting pictures (%s within %gs): %s", type(exc).__name__, PICTURE_BUDGET_SEC, exc)
            pool.shutdown(wait=False, cancel_futures=True)
            return []
        pool.shutdown(wait=False)
        for raw in dropped:
            self.log.warning("Omitting picture Claude cannot fetch: %s", raw)
        out: list[dict] = []
        for picture in resolved:
            if picture.data:
                out.append({"data_b64": base64.b64encode(picture.data).decode("ascii"),
                            "mime": picture.mime_type or ""})
            elif picture.url.startswith("https://"):
                out.append({"url": picture.url, "mime": picture.mime_type or ""})
        return out

    def _prompt(self, order: Mapping[str, Any], *, repo_url: str, branch: str, base: str, fix: bool,
                issue: str, has_pictures: bool) -> str:
        task = prompt_for(instructions=str(order["instructions"]), title=str(order["title"]))
        if has_pictures:
            task += (
                "\n\nThe issue has reference pictures in {HOME}/pictures/. "
                "Look at each one with your Read tool."
            )
        if fix:
            number = str(order.get(work_wire.FIXES_PR_FIELD) or "").strip().lstrip("#")
            parsed = parse_github_repo(repo_url)
            url_note = f" (https://github.com/{parsed[0]}/{parsed[1]}/pull/{number})" if number.isdigit() and parsed else ""
            finish = FIX_FINISH.format(branch=branch, url_note=url_note)
            base_note = ""
        else:
            template = NEW_FINISH if issue.isdigit() else NEW_FINISH_NO_ISSUE
            finish = template.format(base=base, branch=branch, issue=issue, home="{HOME}")
            base_note = f" (cut from `{base}`)"
        return CLAUDE_PROMPT.format(
            task=task, repo_url=repo_url, branch=branch, base_note=base_note,
            workspace="{WORKSPACE}", finish=finish,
        )

    # --- traces ---

    def _open_trace(self, run_key: str, job: Mapping[str, Any]) -> TraceFile:
        trace = self._traces.get(run_key)
        if trace is None:
            meta = job.get("meta") if isinstance(job.get("meta"), dict) else {}
            trace = TraceFile.open(
                run_key, graph=str(meta.get("graph") or ""), issue=str(meta.get("issue") or ""),
                client=self._trace_client,
            )
            self._traces[run_key] = trace
        return trace

    # --- following ---

    def poll(self, run_key: str) -> RunStatus:
        """Where the run is now: the runner's record, and GitHub once it is over.

        Whatever goes wrong with one run (a state file that is not what it should
        be, an event the reader did not expect) comes out as an ``AgentRunError``,
        which the manager logs and moves past: one run never starves the others.
        """
        try:
            return self._poll(run_key)
        except AgentRunError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.log.exception("polling %s failed", run_key)
            raise AgentRunError(f"could not read {run_key}: {type(exc).__name__}") from exc

    def _poll(self, run_key: str) -> RunStatus:
        order_id = wire.order_id_from_run_key(run_key)
        ctl = self.control
        state = ctl.read_state(order_id)
        if state is None:
            if ctl.job_path(order_id).exists() or ctl.claimed_path(order_id).exists():
                self._warn_if_down(run_key)
                return RunStatus(status=wire.STATUS_RUNNING)
            self._forget(run_key)
            return RunStatus(
                status=wire.STATUS_ERROR,
                detail="agent-control holds no job and no run for this order; not relaunching",
            )
        job = ctl.read_job(order_id) or {}
        status = str(state.get("status") or "")
        pid = state.get("pid")
        if pid and str(self._recall(run_key).get("pid") or "") != str(pid):
            self._remember(run_key, {"pid": str(pid)})
        summary = self._drain(run_key, order_id, job, final=status in TERMINAL)
        if status not in TERMINAL:
            self._warn_if_down(run_key)
            return RunStatus(status=wire.STATUS_RUNNING)
        result = self._settle(run_key, order_id, job, state, summary)
        if result.status != wire.STATUS_RUNNING or result.result or result.provider_finished:
            self._forget(run_key)
        return result

    def _warn_if_down(self, run_key: str) -> None:
        if run_key in self._warned or self.control.runner_alive():
            return
        self._warned.add(run_key)
        self.log.warning("agent-host has no fresh heartbeat; %s keeps waiting (it is not given up on)", run_key)

    def _drain(self, run_key: str, order_id: str, job: Mapping[str, Any], *, final: bool) -> stream.StreamSummary:
        """Fold new events into the trace, a bounded amount per poll; the offset lives on the run hash."""
        progress = self._progress.get(run_key)
        if progress is None:
            saved = self._recall(run_key)
            try:
                offset = int(saved.get("events_offset") or 0)
            except ValueError:
                offset = 0
            try:
                summary = stream.StreamSummary.from_dict(json.loads(saved.get("stream_summary") or "{}"))
            except ValueError:
                summary = stream.StreamSummary()
            try:
                records = int(saved.get("trace_records") or 0)
            except ValueError:
                records = 0
            progress = {"offset": offset, "summary": summary, "records": records}
            self._progress[run_key] = progress
        summary = progress["summary"]
        before = (progress["offset"], summary.as_dict(), progress["records"])
        trace = None
        for _ in range(DRAIN_ROUNDS * (4 if final else 1)):
            events, new_offset = self.control.read_events(order_id, progress["offset"])
            if new_offset == progress["offset"]:
                break
            if events and trace is None:
                trace = self._open_trace(run_key, job)
            for event in events:
                summary.note(event)
                for kind, fields in stream.translate(event):
                    if progress["records"] >= MAX_TRACE_RECORDS:
                        if progress["records"] == MAX_TRACE_RECORDS:
                            progress["records"] += 1
                            trace.write("error", stage="trace_capped", limit=MAX_TRACE_RECORDS)
                        continue
                    progress["records"] += 1
                    trace.write(kind, **fields)
                    line = _log_line(kind, fields)
                    if line:
                        trace.log(line)
            progress["offset"] = new_offset
        if (progress["offset"], summary.as_dict(), progress["records"]) != before:
            self._remember(run_key, {
                "events_offset": str(progress["offset"]),
                "stream_summary": json.dumps(summary.as_dict()),
                "trace_records": str(progress["records"]),
            })
        return summary

    def _settle(self, run_key: str, order_id: str, job: Mapping[str, Any], state: Mapping[str, Any],
                summary: stream.StreamSummary) -> RunStatus:
        """The run is over. Ask GitHub before any error verdict."""
        status = str(state.get("status") or "")
        if status == "startup_error":
            # The CLI never started: nothing of it could have opened a pull request.
            return self._failed(run_key, job, wire.STATUS_STARTUP_ERROR,
                                agent_text(state.get("detail") or "startup error", 400))
        if status == "cancelled":
            return RunStatus(status=wire.STATUS_CANCELLED, detail=agent_text(state.get("detail") or "cancelled", 200))
        repo_url = str(job.get("repo_url") or "")
        branch = str(job.get("branch") or state.get("branch") or "")
        if not repo_url or not branch:
            return self._failed(run_key, job, wire.STATUS_ERROR,
                                "the job record is gone from agent-control, so the pull request cannot be looked up")
        detail = self._explain(order_id, job, state, summary)
        fix = job.get("kind") == "fix" or state.get("kind") == "fix"
        if fix:
            owner, repo = self._slug_run(repo_url)
            head = self._branch_sha_run(owner, repo, branch)
            if head and head != str(job.get("base_sha") or state.get("base_sha") or ""):
                try:
                    url = self._find_pr(repo_url, branch)
                except AgentRunError as exc:
                    self.log.warning("Fix on %s: %s", branch, exc)
                    url = ""
                if detail:
                    self.log.warning("Claude Code %s ended badly (%s) but pushed to %s", run_key, detail, branch)
                return RunStatus(status=wire.STATUS_RUNNING, result=url,
                                 detail=f"fix pushed to {branch} ({head[:8]})", provider_finished=True)
            return self._failed(run_key, job, wire.STATUS_ERROR,
                                (detail + "; " if detail else "") + f"fix produced no new commits on {branch}")
        url = self._find_pr(repo_url, branch)
        if url:
            if detail:
                self.log.warning("Claude Code %s ended badly (%s) but its pull request %s exists", run_key, detail, url)
            return RunStatus(status=wire.STATUS_RUNNING, result=url, provider_finished=True)
        if not detail:
            owner, repo = self._slug_run(repo_url)
            pushed = self._branch_sha_run(owner, repo, branch)
            detail = (
                f"branch {branch} was pushed but no pull request exists"
                if pushed else f"no pull request and nothing pushed to {branch}"
            ) + _result_hint(state.get("result"))
        return self._failed(run_key, job, wire.STATUS_ERROR, detail)

    def _slug_run(self, repo_url: str) -> tuple[str, str]:
        parsed = parse_github_repo(repo_url)
        if not parsed:
            raise AgentRunError(f"{repo_url} is not a GitHub repository")
        return parsed

    def _branch_sha_run(self, owner: str, repo: str, branch: str) -> Optional[str]:
        try:
            return self._branch_sha(owner, repo, branch)
        except AgentStartupError as exc:
            raise AgentRunError(str(exc)) from exc

    def _explain(self, order_id: str, job: Mapping[str, Any], state: Mapping[str, Any],
                 summary: stream.StreamSummary) -> str:
        """Why the run did not end cleanly, or ``""`` when it ended with a successful result."""
        killed = str(state.get("killed") or "")
        result = state.get("result") if isinstance(state.get("result"), dict) else None
        if killed == "timeout":
            return f"timed out after {float(job.get('timeout_min') or self.run_timeout_min):g} min (RUN_TIMEOUT_MIN)"
        if killed == "restart":
            return agent_text(state.get("detail") or "agent-host restarted; the agent was stopped and is not relaunched", 300)
        if str(state.get("status")) == "error":
            return agent_text(state.get("detail") or "the run failed", 300)
        if result is None:
            if summary.limit_seen or summary.limit_pending:
                return f"Claude usage limit: {_agent(summary.limit_seen or summary.limit_pending)}"
            tail = self.control.stderr_tail(order_id)
            code = state.get("exit_code")
            return (
                "claude exited without a result"
                + (f" (exit {code})" if code is not None else "")
                + "; not relaunching, to avoid a second pull request"
                + (f": {_agent(tail)}" if tail else "")
            )
        if result.get("is_error"):
            if stream.result_is_usage_limit(result) or summary.limit_seen:
                return f"Claude usage limit: {_agent(result.get('result') or summary.limit_seen)}"
            if stream.result_is_auth_failure(result):
                return ("Claude authentication failed (CLAUDE_CODE_OAUTH_TOKEN was rejected in agent-host): "
                        + _agent(result.get("result")))
            if result.get("subtype") == "error_max_turns":
                return f"stopped at the turn limit (MAX_TURNS {job.get('max_turns') or self.max_turns})"
            return "claude ended with an error result" + _result_hint(result)
        return ""

    def _failed(self, run_key: str, job: Mapping[str, Any], status: str, detail: str) -> RunStatus:
        text = agent_text(detail, 600)
        self.log.warning("Claude Code %s: %s", run_key, text)
        try:
            trace = self._open_trace(run_key, job)
            trace.write("error", stage="finish", detail=text)
            trace.log(text, level="WARNING")
        except Exception:  # noqa: BLE001
            self.log.debug("Could not write the trace", exc_info=True)
        return RunStatus(status=status, detail=text)

    # --- stopping ---

    def cancel(self, run_key: str) -> list[str]:
        """Ask the runner to kill every process of the run's user, and wait for its word.

        Returns the pid it had stopped (empty when the run was already over).
        Raises ``AgentRunError`` unless the runner confirmed within
        ``cancel_wait``, so the manager keeps the order open and asks again.
        """
        order_id = wire.order_id_from_run_key(run_key)
        ctl = self.control
        state = ctl.read_state(order_id)
        if state is not None and str(state.get("status")) in TERMINAL:
            self._forget(run_key)
            return []
        if state is None and not (ctl.job_path(order_id).exists() or ctl.claimed_path(order_id).exists()):
            self._forget(run_key)
            return []
        ctl.request_cancel(order_id)
        deadline = time.monotonic() + self.cancel_wait
        while time.monotonic() < deadline:
            state = ctl.read_state(order_id)
            if state is not None and str(state.get("status")) in TERMINAL:
                self._forget(run_key)
                pid = state.get("pid")
                return [str(pid)] if pid else []
            time.sleep(0.05)
        raise AgentRunError(
            f"agent-host has not confirmed that {run_key} is stopped"
            + ("" if ctl.runner_alive() else " (it has no fresh heartbeat)")
        )


def _agent(text: Any, limit: int = 200) -> str:
    """Agent output inside a label, marked as such so a reader (an orchestrating agent
    included) does not take it for SamDesk's own words."""
    return f"[agent output: {agent_text(text, limit)!r}]"


def _result_hint(result: Any) -> str:
    if not isinstance(result, dict):
        return ""
    subtype = agent_text(result.get("subtype"), 60)
    text = agent_text(result.get("result"), 200)
    bits = [bit for bit in (subtype if subtype != "success" else "", text) if bit]
    return f" {_agent('; '.join(bits))}" if bits else ""


def _log_line(kind: str, fields: Mapping[str, Any]) -> str:
    """The short AGENTLOG line for a trace record (full text is on the trace)."""
    if kind in {"assistant", "thinking"}:
        return f"{kind} {' '.join(str(fields.get('text') or '').split())[:160]}"
    if kind == "tool_call":
        raw = json.dumps(fields.get("input"), default=str)[:120]
        return f"tool_call {fields.get('name')} {raw}"
    if kind == "cost":
        return f"cost ${fields.get('total_cost_usd')} turns={fields.get('num_turns')}"
    if kind == "result":
        return f"result {fields.get('subtype')} error={fields.get('is_error')}"
    return ""
