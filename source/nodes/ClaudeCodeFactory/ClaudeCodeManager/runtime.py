"""Claude Code as an AgentFactory: the CLI in this container, on subscription usage.

The three verbs of ``samdesk_contracts.factory`` answered with a local process:

* ``launch`` clones the repository into ``$AGENT_WORKDIR/<order_id>``, prepares
  the branch, and starts ``claude -p`` as the unprivileged ``agent`` user in its
  own process group, its stdout appended to ``<workspace>/.samdesk/events.jsonl``.
* ``poll`` tails that file from a stored byte offset (so a restarted back-end
  reattaches to a process that outlived it) and, once the process has exited,
  looks the pull request up through GitHub's REST API. The agent's own words are
  never trusted for the URL.
* ``cancel`` sends SIGTERM to the process group, SIGKILL after a grace period, and
  raises unless the process is gone.

Two rules shape everything:

* **The subscription, not the API.** The child's environment is built from
  scratch (``workspace.child_env``): ``CLAUDE_CODE_OAUTH_TOKEN``, ``GH_TOKEN``,
  ``HOME``, ``PATH``. ``ANTHROPIC_API_KEY`` is never passed, because the CLI
  prefers it to the OAuth token and would bill the API. An empty OAuth token
  refuses the launch.
* **Never launch twice.** A second launch for an order opens a second pull
  request. A workspace that already holds a ``run.json`` is refused, and a process
  that died without a terminal ``result`` event is an ``error``, not a retry.

The pull request is the agent's to open (``gh pr create`` inside its prompt);
this module only finds it afterwards.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import signal
import subprocess
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping, Optional
from urllib.parse import urlparse

from samdesk_contracts import (
    AgentError,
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
    canonical_github_repo,
    choose_base_branch,
    prompt_for,
)
from ClaudeCodeManager import stream
from ClaudeCodeManager import workspace as ws

DEFAULT_MAX_TURNS = 200
DEFAULT_RUN_TIMEOUT_MIN = 60.0
# SIGTERM, then this long, then SIGKILL; then this long to see it gone.
TERM_GRACE_SEC = 10.0
KILL_WAIT_SEC = 5.0
# A prompt this long goes in on stdin instead of argv (the kernel caps one
# argument at 128 KiB).
ARGV_PROMPT_LIMIT = 100_000
PICTURE_MAX_BYTES = 10 * 1024 * 1024

_EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
}

CLAUDE_PROMPT = """{task}

Workspace: you are in a clone of {repo_url} on the branch `{branch}`{base_note}.
Work only inside this directory. Do not touch other branches.

When the work is done:
1. Commit it on `{branch}` with a message that says what changed and why.
2. Push it with `git push -u origin {branch}`.
{finish}
"""

NEW_FINISH = """3. Open the pull request: `gh pr create --base {base} --head {branch} --title "{title}" --body "<what changed and why>"`.
   The body must contain the line `Closes #{issue}` exactly once.
4. End your final message with the pull request URL on its own line."""

NEW_FINISH_NO_ISSUE = """3. Open the pull request: `gh pr create --base {base} --head {branch} --title "{title}" --body "<what changed and why>"`.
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
    """``samdesk/issue-<n>-<short order id>`` for a new order."""
    short = "".join(ch for ch in str(order["order_id"]) if ch.isalnum())[:8] or "order"
    issue = str(order.get("issue") or "").strip().lstrip("#")
    if issue.isdigit():
        return f"samdesk/issue-{issue}-{short}"
    return f"samdesk/order-{short}"


def _default_download(url: str) -> tuple[bytes, str]:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError(f"not an https picture URL: {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "SamDesk-ClaudeCodeFactory"})
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - https only
        data = response.read(PICTURE_MAX_BYTES + 1)
        mime = str(response.headers.get_content_type() or "")
    if len(data) > PICTURE_MAX_BYTES:
        raise ValueError("picture is larger than 10 MiB")
    return data, mime


class ClaudeCodeFactory:
    """Launch and follow Claude Code processes. Implements ``AgentFactory``."""

    log_name = "ClaudeCodeFactory.runtime"

    def __init__(
        self,
        *,
        workdir: Optional[str] = None,
        claude_bin: str = "claude",
        max_turns: int = DEFAULT_MAX_TURNS,
        run_timeout_min: float = DEFAULT_RUN_TIMEOUT_MIN,
        github: Optional[Callable[..., Any]] = None,
        clone_url: Optional[Callable[[str], str]] = None,
        picture_download: Optional[Callable[[str], tuple[bytes, str]]] = None,
        trace_client: Any = None,
        term_grace: float = TERM_GRACE_SEC,
        kill_wait: float = KILL_WAIT_SEC,
        path: str = ws.DEFAULT_PATH,
    ) -> None:
        self.log = logging.getLogger(self.log_name)
        self._workdir = workdir
        self.claude_bin = claude_bin
        self.max_turns = int(max_turns)
        self.run_timeout_min = float(run_timeout_min)
        self._github = github or github_request
        self._clone_url = clone_url
        self._download = picture_download or _default_download
        self._trace_client = trace_client
        self.term_grace = float(term_grace)
        self.kill_wait = float(kill_wait)
        self._path = path
        self._on_agent: Optional[Callable[[str, str], None]] = None
        self._extras: Optional[Callable[[str, Mapping[str, str]], None]] = None
        self._procs: dict[str, subprocess.Popen] = {}
        self._traces: dict[str, TraceFile] = {}

    # --- manager hooks ---

    def bind_on_agent(self, callback: Optional[Callable[[str, str], None]]) -> None:
        """The manager's registry write, called before the process starts."""
        self._on_agent = callback

    def bind_extras(self, callback: Optional[Callable[[str, Mapping[str, str]], None]]) -> None:
        """Where ``pid`` and ``session_id`` go on ``CLAUDECODERUN``."""
        self._extras = callback

    def _notify_agent(self, run_key: str, run_id: str) -> None:
        if self._on_agent is not None:
            self._on_agent(run_key, run_id)

    def close(self) -> None:
        """Nothing to close: processes belong to the run, not to this object."""

    # --- places ---

    def workdir(self) -> Path:
        text = str(self._workdir or os.environ.get("AGENT_WORKDIR") or "").strip()
        if not text:
            raise AgentStartupError("AGENT_WORKDIR is not set", retryable=True)
        return Path(text)

    def workspace_for(self, order_id: str) -> Path:
        return self.workdir() / str(order_id)

    def _workspace_of(self, run_key: str) -> Path:
        return self.workspace_for(wire.order_id_from_run_key(run_key))

    def _clone_source(self, repo_url: str) -> str:
        if self._clone_url is not None:
            return self._clone_url(repo_url)
        url, _name = canonical_github_repo(repo_url)
        return url

    # --- launching ---

    def launch(self, order: Mapping[str, Any]) -> RunHandle:
        """Start Claude Code for one parsed WORK order."""
        order_id = str(order["order_id"])
        run_key = run_key_for(order_id)
        repo_url = str(order["repo_url"])
        title = str(order["title"])
        fix = is_fix_order(order)
        oauth, gh_token = self._secrets()
        model = self._model(order)
        self._require_binary()
        workspace = self.workspace_for(order_id)
        if ws.state_path(workspace).exists():
            # A process was already started for this order. Starting another
            # would open a second pull request.
            raise AgentRunError(
                f"order {order_id} already has a Claude Code run in {workspace}; "
                "not launching again"
            )
        home = self._prepare_home(order_id)
        env = ws.child_env(home=str(home), oauth_token=oauth, gh_token=gh_token, path=self._path)
        secrets = (oauth, gh_token)
        branch, base, base_sha = self._prepare_workspace(
            order, workspace, env, secrets, fix=fix
        )
        state_folder = ws.state_dir(workspace)
        state_folder.mkdir(parents=True, exist_ok=True)
        # Local state files are not worth committing.
        self._exclude_state(workspace)
        pictures = self._write_pictures(order, workspace)
        session_id = str(uuid.uuid4())
        prompt = self._prompt(
            order, branch=branch, base=base, fix=fix, pictures=pictures, workspace=workspace
        )
        (state_folder / ws.PROMPT_FILE).write_text(prompt, encoding="utf-8")
        argv = [
            self.claude_bin,
            "-p",
            prompt,
            "--output-format",
            "stream-json",
            "--verbose",
            "--model",
            model,
            "--permission-mode",
            "bypassPermissions",
            "--max-turns",
            str(self.max_turns),
            "--session-id",
            session_id,
        ]
        stdin: Any = subprocess.DEVNULL
        stdin_file = None
        if len(prompt.encode("utf-8")) > ARGV_PROMPT_LIMIT:
            del argv[2]  # the prompt argument; ``claude -p`` then reads stdin
            stdin_file = open(state_folder / ws.PROMPT_FILE, "rb")  # noqa: SIM115
            stdin = stdin_file
        state: dict[str, Any] = {
            "run_key": run_key,
            "order_id": order_id,
            "repo_url": repo_url,
            "title": title,
            "issue": str(order.get("issue") or "").strip().lstrip("#"),
            "graph": str(order.get("graph") or ""),
            "fixes_pr": str(order.get(work_wire.FIXES_PR_FIELD) or "").strip().lstrip("#"),
            "fix": fix,
            "branch": branch,
            "base": base,
            "base_sha": base_sha,
            "model": model,
            "session_id": session_id,
            "started_at": time.time(),
            "timeout_min": self.run_timeout_min,
            "offset": 0,
            "pid": 0,
            "pid_start": "",
            "spawning": True,
            "killed": "",
            "summary": {},
        }
        # Written before the process exists: a crash between here and the
        # ``pid`` below is found as "launch interrupted", never relaunched.
        ws.save_state(workspace, state)
        self._notify_agent(run_key, "")
        trace = self._trace(state)
        trace.write(
            "run",
            run_id=session_id,
            prompt=prompt,
            pictures=len(pictures),
            order_id=order_id,
            repo_url=repo_url,
            title=title,
            model=model,
            branch=branch,
            base=base,
            fix=fix,
        )
        self.log.info(
            "Launching Claude Code model=%s order=%s branch=%s base=%s%s",
            model,
            order_id,
            branch,
            base,
            " (fix)" if fix else "",
        )
        events = open(state_folder / ws.EVENTS_FILE, "ab")  # noqa: SIM115
        errors = open(state_folder / ws.STDERR_FILE, "ab")  # noqa: SIM115
        try:
            proc = subprocess.Popen(
                argv,
                cwd=str(workspace),
                env=env,
                stdin=stdin,
                stdout=events,
                stderr=errors,
                start_new_session=True,
                **ws.spawn_identity(),
            )
        except (OSError, ValueError) as exc:
            # No process exists, so the order may be launched again.
            try:
                ws.state_path(workspace).unlink()
            except OSError:
                pass
            reason = ws.scrub(str(exc), *secrets)
            raise AgentStartupError(
                f"claude could not be started: {reason}", retryable=True
            ) from exc
        finally:
            events.close()
            errors.close()
            if stdin_file is not None:
                stdin_file.close()
        self._procs[run_key] = proc
        state.update(
            pid=proc.pid, pid_start=ws.proc_start_ticks(proc.pid), spawning=False
        )
        ws.save_state(workspace, state)
        self._put_extras(
            run_key, {"pid": str(proc.pid), "session_id": session_id, "branch": branch}
        )
        self._notify_agent(run_key, session_id)
        self.log.info("Claude Code %s running (pid %s, session %s)", run_key, proc.pid, session_id)
        return RunHandle(run_key=run_key, run_id=session_id)

    def _put_extras(self, run_key: str, fields: Mapping[str, str]) -> None:
        if self._extras is None:
            return
        try:
            self._extras(run_key, fields)
        except Exception:  # noqa: BLE001 - the registry extras are display only
            self.log.warning("Could not record %s on %s", sorted(fields), run_key, exc_info=True)

    def _secrets(self) -> tuple[str, str]:
        oauth = get_secret("CLAUDE_CODE_OAUTH_TOKEN")
        if not oauth:
            raise AgentStartupError(
                "CLAUDE_CODE_OAUTH_TOKEN is not set: this factory runs on the Claude "
                "subscription and never falls back to ANTHROPIC_API_KEY. Run "
                "`claude setup-token`, store the token, and recreate the canvas.",
                retryable=True,
            )
        gh_token = get_secret("GH_TOKEN")
        if not gh_token:
            raise AgentStartupError(
                "GH_TOKEN is not set: the agent opens its own pull request", retryable=True
            )
        return oauth, gh_token

    def _model(self, order: Mapping[str, Any]) -> str:
        chosen = str(order.get("who") or order.get("model") or "").strip()
        if chosen == DEFAULT_MODEL:
            # The WORK default when nothing was chosen. Not a Cursor model pick.
            chosen = ""
        try:
            return model_for_provider(chosen, "anthropic") or DEFAULT_ANTHROPIC_MODEL
        except ModelProviderError as exc:
            raise AgentStartupError(str(exc)) from exc

    def _require_binary(self) -> None:
        found = shutil.which(self.claude_bin, path=self._path) or shutil.which(self.claude_bin)
        if not found:
            raise AgentStartupError(
                f"the Claude Code CLI ({self.claude_bin!r}) is not installed in this container",
                retryable=True,
            )
        self.claude_bin = found

    def _prepare_home(self, order_id: str) -> Path:
        """A fresh ``HOME`` for this run: git identity, the credential helper, nothing else."""
        root = self.workdir() / ws.HOMES_DIR
        home = root / order_id
        if home.exists():
            shutil.rmtree(home, ignore_errors=True)
        home.mkdir(parents=True, exist_ok=True)
        (home / ".gitconfig").write_text(ws.GITCONFIG, encoding="utf-8")
        for folder in (root, home):
            ws.give_to_agent(folder)
        ws.give_to_agent(home / ".gitconfig")
        return home

    def _prepare_workspace(
        self,
        order: Mapping[str, Any],
        workspace: Path,
        env: Mapping[str, str],
        secrets: tuple[str, ...],
        *,
        fix: bool,
    ) -> tuple[str, str, str]:
        """Clone and check out. ``(branch, base, head sha)``."""
        repo_url = str(order["repo_url"])
        source = self._clone_source(repo_url)
        if workspace.exists():
            # A launch that failed before the process started (no run.json).
            shutil.rmtree(workspace, ignore_errors=True)
        workspace.parent.mkdir(parents=True, exist_ok=True)
        try:
            done = ws.git(["clone", "--no-tags", source, str(workspace)], cwd=None, env=env, secrets=secrets)
            if done.returncode != 0:
                detail = (done.stderr or done.stdout or "git clone failed").strip()
                raise AgentStartupError(f"Could not clone {repo_url}: {detail}", retryable=True)
            heads = [
                line.strip()
                for line in ws.git_text(
                    ["for-each-ref", "--format=%(refname:strip=3)", "refs/remotes/origin"],
                    cwd=workspace,
                    env=env,
                ).splitlines()
                if line.strip() and line.strip() != "HEAD"
            ]
            ref = str(order.get("ref") or "").strip()
            if fix:
                if ref not in heads:
                    raise AgentStartupError(
                        f"Branch {ref!r} does not exist on {repo_url}"
                        if ref
                        else f"A fix order for {repo_url} names no branch (ref is empty)",
                        retryable=True,
                    )
                ws.git_text(["checkout", ref], cwd=workspace, env=env)
                branch, base = ref, ref
            else:
                if ref:
                    if ref not in heads:
                        raise AgentStartupError(
                            f"Branch {ref!r} does not exist on {repo_url}", retryable=True
                        )
                    base = ref
                else:
                    base = choose_base_branch(heads, repo_url=repo_url)
                    self.log.info(
                        "Selected base branch %s for %s (priority %s)",
                        base,
                        repo_url,
                        " -> ".join(BASE_BRANCH_CANDIDATES),
                    )
                branch = branch_name(order)
                ws.git_text(
                    ["checkout", "-B", branch, f"origin/{base}"], cwd=workspace, env=env
                )
            sha = ws.git_text(["rev-parse", "HEAD"], cwd=workspace, env=env)
        except AgentStartupError:
            shutil.rmtree(workspace, ignore_errors=True)
            raise
        except ws.GitFailure as exc:
            shutil.rmtree(workspace, ignore_errors=True)
            raise AgentStartupError(
                ws.scrub(f"Could not prepare {repo_url}: {exc}", *secrets), retryable=True
            ) from exc
        return branch, base, sha

    @staticmethod
    def _exclude_state(workspace: Path) -> None:
        exclude = workspace / ".git" / "info" / "exclude"
        try:
            exclude.parent.mkdir(parents=True, exist_ok=True)
            with exclude.open("a", encoding="utf-8") as handle:
                handle.write(f"\n{ws.STATE_DIR}/\n")
        except OSError:
            pass

    def _write_pictures(self, order: Mapping[str, Any], workspace: Path) -> list[str]:
        """Issue pictures as files under ``.samdesk/pictures/``. Relative paths."""
        listed = parse_pictures(order.get("pictures"))
        if not listed:
            return []
        url, _name = canonical_github_repo(str(order["repo_url"]))
        try:
            pictures, dropped = resolve_issue_pictures(
                listed, repo_url=url, issue=str(order.get("issue") or ""), api=self._github
            )
        except Exception as exc:  # noqa: BLE001 - pictures are context, not the order
            self.log.warning("Could not resolve issue pictures: %s", exc)
            return []
        for raw in dropped:
            self.log.warning("Omitting picture Claude cannot fetch: %s", raw)
        folder = ws.state_dir(workspace) / ws.PICTURES_DIR
        folder.mkdir(parents=True, exist_ok=True)
        paths: list[str] = []
        for index, picture in enumerate(pictures, start=1):
            data, mime = picture.data, picture.mime_type
            if not data and picture.url:
                try:
                    data, fetched = self._download(picture.url)
                    mime = mime or fetched
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("Omitting picture %s: %s", picture.url, exc)
                    continue
            if not data:
                continue
            ext = _EXT_BY_MIME.get(str(mime).lower()) or Path(urlparse(picture.url).path).suffix or ".img"
            target = folder / f"picture-{index}{ext}"
            target.write_bytes(data)
            target.chmod(0o644)
            paths.append(f"{ws.STATE_DIR}/{ws.PICTURES_DIR}/{target.name}")
        folder.chmod(0o755)
        return paths

    def _prompt(
        self,
        order: Mapping[str, Any],
        *,
        branch: str,
        base: str,
        fix: bool,
        pictures: list[str],
        workspace: Path,
    ) -> str:
        task = prompt_for(instructions=str(order["instructions"]), title=str(order["title"]))
        if pictures:
            listing = "\n".join(f"- {path}" for path in pictures)
            task += (
                "\n\nThe issue has reference pictures. Look at them with your Read tool:\n"
                + listing
            )
        issue = str(order.get("issue") or "").strip().lstrip("#")
        title = str(order["title"]).replace('"', "'")
        if fix:
            number = str(order.get(work_wire.FIXES_PR_FIELD) or "").strip().lstrip("#")
            slug = parse_github_repo(canonical_github_repo(str(order["repo_url"]))[0])
            url_note = ""
            if number.isdigit() and slug:
                url_note = f" (https://github.com/{slug[0]}/{slug[1]}/pull/{number})"
            finish = FIX_FINISH.format(branch=branch, url_note=url_note)
            base_note = ""
        else:
            fmt = NEW_FINISH if issue.isdigit() else NEW_FINISH_NO_ISSUE
            finish = fmt.format(base=base, branch=branch, title=title, issue=issue)
            base_note = f" (cut from `{base}`)"
        _ = workspace
        return CLAUDE_PROMPT.format(
            task=task,
            repo_url=str(order["repo_url"]),
            branch=branch,
            base_note=base_note,
            finish=finish,
        )

    # --- traces ---

    def _trace(self, state: Mapping[str, Any]) -> TraceFile:
        run_key = str(state["run_key"])
        trace = self._traces.get(run_key)
        if trace is None:
            trace = TraceFile.open(
                run_key,
                graph=str(state.get("graph") or ""),
                issue=str(state.get("issue") or ""),
                client=self._trace_client,
            )
            self._traces[run_key] = trace
        return trace

    # --- following ---

    def poll(self, run_key: str) -> RunStatus:
        """Where the run is now. Reattaches by ``run.json``, so a restart loses nothing."""
        workspace = self._workspace_of(run_key)
        state = ws.load_state(workspace)
        if state is None:
            return RunStatus(
                status=wire.STATUS_ERROR,
                detail=f"no run state in {workspace}; the workspace is gone, not relaunching",
            )
        if state.get("spawning") and not state.get("pid"):
            self._forget(run_key)
            return RunStatus(
                status=wire.STATUS_ERROR,
                detail="the launch was interrupted before the process was recorded; "
                "not relaunching (check the workspace and open pull requests)",
            )
        alive = self._alive(run_key, state)
        summary = self._drain(run_key, state, workspace)
        if alive:
            elapsed = time.time() - float(state.get("started_at") or time.time())
            limit = float(state.get("timeout_min") or self.run_timeout_min) * 60.0
            if limit > 0 and elapsed > limit:
                self._terminate(run_key, state, workspace, reason="timeout")
                return RunStatus(
                    status=wire.STATUS_ERROR,
                    detail=f"timed out after {state.get('timeout_min'):g} min (RUN_TIMEOUT_MIN); "
                    "the process was stopped",
                )
            return RunStatus(status=wire.STATUS_RUNNING)
        return self._finish(run_key, state, workspace, summary)

    def _finish(
        self, run_key: str, state: dict[str, Any], workspace: Path, summary: stream.StreamSummary
    ) -> RunStatus:
        """The process has exited. Decide what it produced."""
        self._sweep_group(state)
        killed = str(state.get("killed") or "")
        code = self._exit_code(run_key)
        if killed == "timeout":
            return self._error(
                state, f"timed out after {state.get('timeout_min'):g} min (RUN_TIMEOUT_MIN)"
            )
        if killed == "cancel":
            return RunStatus(status=wire.STATUS_CANCELLED, detail="cancelled")
        result = summary.result
        if result is None:
            if summary.usage_limit:
                return self._error(state, f"Claude usage limit: {summary.usage_limit}")
            if summary.auth_failed:
                return self._error(
                    state, "Claude authentication failed (CLAUDE_CODE_OAUTH_TOKEN was rejected)"
                )
            tail = self._stderr_tail(workspace)
            return self._error(
                state,
                "claude exited without a result"
                + (f" (exit {code})" if code is not None else "")
                + "; not relaunching, to avoid a second pull request"
                + (f": {tail}" if tail else ""),
            )
        branch = str(state["branch"])
        if state.get("fix"):
            pushed, head = self._fix_progress(state, workspace)
            if not pushed:
                if summary.usage_limit and result.get("is_error"):
                    return self._error(state, f"Claude usage limit: {summary.usage_limit}")
                return self._error(
                    state, f"fix produced no new commits on {branch}" + self._result_hint(result)
                )
            try:
                url = self._find_pr(state)
            except AgentRunError as exc:
                # The pull is already known to the manager (fixes_pr / issue);
                # a failed lookup must not turn pushed commits into a failure.
                self.log.warning("Fix on %s: %s", branch, exc)
                url = ""
            return RunStatus(
                status=wire.STATUS_RUNNING,
                result=url,
                detail=f"fix pushed to {branch} ({head[:8]})",
                provider_finished=True,
            )
        url = self._find_pr(state)
        if url:
            if result.get("is_error"):
                self.log.warning(
                    "Claude Code %s ended with an error result (%s) but its pull request %s exists",
                    run_key,
                    result.get("subtype"),
                    url,
                )
            return RunStatus(
                status=wire.STATUS_RUNNING, result=url, provider_finished=True
            )
        if result.get("is_error"):
            if summary.usage_limit:
                return self._error(state, f"Claude usage limit: {summary.usage_limit}")
            if summary.auth_failed:
                return self._error(
                    state,
                    "Claude authentication failed (CLAUDE_CODE_OAUTH_TOKEN was rejected): "
                    + str(result.get("result") or ""),
                )
        remote = self._remote_sha(state, workspace)
        where = (
            f"branch {branch} was pushed but no pull request exists"
            if remote
            else f"no pull request and nothing pushed to {branch}"
        )
        return self._error(state, where + self._result_hint(result))

    def _error(self, state: Mapping[str, Any], detail: str) -> RunStatus:
        text = ws.scrub(detail, *self._known_secrets())
        self.log.warning("Claude Code %s: %s", state.get("run_key"), text)
        try:
            self._trace(state).write("error", stage="finish", detail=text)
            self._trace(state).log(text, level="WARNING")
        except Exception:  # noqa: BLE001
            self.log.debug("Could not write the trace", exc_info=True)
        return RunStatus(status=wire.STATUS_ERROR, detail=text)

    @staticmethod
    def _known_secrets() -> tuple[str, ...]:
        return (get_secret("CLAUDE_CODE_OAUTH_TOKEN"), get_secret("GH_TOKEN"))

    @staticmethod
    def _result_hint(result: Mapping[str, Any]) -> str:
        subtype = str(result.get("subtype") or "")
        text = " ".join(str(result.get("result") or "").split())[:200]
        bits = [bit for bit in (subtype if subtype != "success" else "", text) if bit]
        return f" (claude said: {'; '.join(bits)})" if bits else ""

    @staticmethod
    def _stderr_tail(workspace: Path) -> str:
        try:
            raw = (ws.state_dir(workspace) / ws.STDERR_FILE).read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError:
            return ""
        return " ".join(raw.split())[-300:]

    def _exit_code(self, run_key: str) -> Optional[int]:
        proc = self._procs.get(run_key)
        return None if proc is None else proc.poll()

    def _forget(self, run_key: str) -> None:
        self._procs.pop(run_key, None)
        self._traces.pop(run_key, None)

    # --- the event file ---

    def _drain(
        self, run_key: str, state: dict[str, Any], workspace: Path
    ) -> stream.StreamSummary:
        """Read the events written since the stored offset, trace them, and remember the rest."""
        saved = state.get("summary") if isinstance(state.get("summary"), dict) else {}
        summary = stream.StreamSummary(
            session_id=str(saved.get("session_id") or ""),
            model=str(saved.get("model") or ""),
            result=saved.get("result") if isinstance(saved.get("result"), dict) else None,
            auth_failed=bool(saved.get("auth_failed")),
            usage_limit=str(saved.get("usage_limit") or ""),
            events=int(saved.get("events") or 0),
        )
        path = ws.state_dir(workspace) / ws.EVENTS_FILE
        offset = int(state.get("offset") or 0)
        try:
            with path.open("rb") as handle:
                handle.seek(offset)
                chunk = handle.read()
        except OSError:
            return summary
        end = chunk.rfind(b"\n")
        if end < 0:
            return summary
        complete = chunk[: end + 1]
        trace = self._trace(state)
        for raw in complete.decode("utf-8", errors="replace").splitlines():
            event = stream.parse_line(raw)
            if event is None:
                continue
            summary.note(event)
            for kind, fields in stream.translate(event):
                trace.write(kind, **fields)
                line = _log_line(kind, fields)
                if line:
                    trace.log(line)
        state["offset"] = offset + len(complete)
        state["summary"] = {
            "session_id": summary.session_id,
            "model": summary.model,
            "result": summary.result,
            "auth_failed": summary.auth_failed,
            "usage_limit": summary.usage_limit,
            "events": summary.events,
        }
        ws.save_state(workspace, state)
        return summary

    # --- GitHub ---

    def _slug(self, state: Mapping[str, Any]) -> tuple[str, str]:
        parsed = parse_github_repo(canonical_github_repo(str(state["repo_url"]))[0])
        if not parsed:
            raise AgentRunError(
                f"cannot look up pull requests: {state['repo_url']} is not a GitHub repository"
            )
        return parsed

    def _find_pr(self, state: Mapping[str, Any]) -> str:
        """The pull request whose head is the run's branch, from GitHub. ``""`` when none.

        Raises ``AgentRunError`` when GitHub cannot be asked: the order stays
        running and the next poll asks again, because "no pull request" must not
        be concluded from a failed call.
        """
        owner, repo = self._slug(state)
        branch = str(state["branch"])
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
        # An open one wins, then the newest. There should only ever be one.
        matching.sort(
            key=lambda row: (row.get("state") == "open", str(row.get("created_at") or "")),
            reverse=True,
        )
        return str(matching[0]["html_url"])

    def _remote_sha(self, state: Mapping[str, Any], workspace: Path) -> str:
        env = self._git_env(workspace)
        done = ws.git(
            ["ls-remote", "origin", f"refs/heads/{state['branch']}"],
            cwd=workspace,
            env=env,
            secrets=self._known_secrets(),
        )
        if done.returncode != 0:
            raise AgentRunError(
                f"Could not read the remote branch {state['branch']}: "
                f"{(done.stderr or done.stdout).strip()}"
            )
        parts = done.stdout.split()
        return parts[0] if parts else ""

    def _git_env(self, workspace: Path) -> dict[str, str]:
        order_id = workspace.name
        home = self.workdir() / ws.HOMES_DIR / order_id
        return ws.child_env(
            home=str(home),
            oauth_token="",
            gh_token=get_secret("GH_TOKEN"),
            path=self._path,
        )

    def _fix_progress(self, state: Mapping[str, Any], workspace: Path) -> tuple[bool, str]:
        """Whether the fix branch now has a commit on the remote that it did not at launch."""
        head = self._remote_sha(state, workspace)
        return bool(head) and head != str(state.get("base_sha") or ""), head

    # --- stopping ---

    def cancel(self, run_key: str) -> list[str]:
        """Stop the process group and return once it is gone.

        Returns the pid it had to stop (empty when it was already over). Raises
        ``AgentRunError`` while it may still be running, so a caller never
        reports an order finished that can still push.
        """
        workspace = self._workspace_of(run_key)
        state = ws.load_state(workspace)
        if state is None or not state.get("pid"):
            return []
        stopped = self._terminate(run_key, state, workspace, reason="cancel")
        self._sweep_group(state)
        return [str(state["pid"])] if stopped else []

    def _alive(self, run_key: str, state: Mapping[str, Any]) -> bool:
        proc = self._procs.get(run_key)
        if proc is not None and proc.pid == state.get("pid"):
            return proc.poll() is None
        return ws.pid_alive(int(state.get("pid") or 0), str(state.get("pid_start") or ""))

    def _terminate(
        self, run_key: str, state: dict[str, Any], workspace: Path, *, reason: str
    ) -> bool:
        """SIGTERM the group, SIGKILL after the grace, verify. ``False``: it was already gone."""
        if not self._alive(run_key, state):
            return False
        pid = int(state["pid"])
        # Recorded first: the process may die between the signal and the save.
        if not state.get("killed"):
            state["killed"] = reason
            ws.save_state(workspace, state)
        self.log.info("Stopping Claude Code %s (pid %s, %s)", run_key, pid, reason)
        self._signal_group(pid, signal.SIGTERM)
        if self._wait_gone(run_key, state, self.term_grace):
            return True
        self.log.warning("Claude Code %s ignored SIGTERM; sending SIGKILL", run_key)
        self._signal_group(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        if self._wait_gone(run_key, state, self.kill_wait):
            return True
        raise AgentRunError(f"Claude Code process {pid} of {run_key} is still running after SIGKILL")

    @staticmethod
    def _signal_group(pid: int, sig: int) -> None:
        try:
            if hasattr(os, "killpg"):
                os.killpg(pid, sig)
            else:  # pragma: no cover - not POSIX
                os.kill(pid, sig)
        except ProcessLookupError:
            pass

    def _wait_gone(self, run_key: str, state: Mapping[str, Any], seconds: float) -> bool:
        deadline = time.monotonic() + max(0.0, seconds)
        while True:
            if not self._alive(run_key, state):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)

    def _sweep_group(self, state: Mapping[str, Any]) -> None:
        """Kill anything the agent left in the process group (a dev server, a watcher).

        Only while the group still has members: then its id cannot have been
        reused. With none left (or no ``/proc``) nothing is signalled, so a
        recycled pid is never mistaken for ours.
        """
        pid = int(state.get("pid") or 0)
        if pid <= 1 or not hasattr(os, "killpg") or not ws.group_has_members(pid):
            return
        try:
            os.killpg(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
            self.log.info("Stopped stray processes of group %s", pid)
        except (ProcessLookupError, PermissionError):
            pass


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
