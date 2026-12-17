"""Cursor's cloud runtime: an agent on someone else's machine.

The three verbs in ``samdesk_contracts.factory`` — start this, where has it
got to, stop it — answered here with the Cursor SDK. Cursor clones the
repository onto its own VM, works there, pushes a branch, and opens a pull
request, so the input is a URL and the output is a link. There is no worktree
to hand over.

Two consequences shape everything below:

* **The agent sees the pushed remote, not your working tree.** Uncommitted work
  is invisible to it, which is why the manager never sends a local path.
* **The run outlives this process.** ``bc-`` ids are durable, so a restarted BE
  reattaches by id rather than losing track of a running agent.

We drive the SDK through ``AsyncClient.launch_bridge`` on a dedicated event-loop
thread. The sync ``Agent.create`` path launches the bridge by ``select()``-ing
its stderr pipe, which raises ``WinError 10038`` on Windows (pipes are not
sockets). Send and ObserveRun default to a 600s stream cap; cloud jobs outlive
it, so the bridge transport's stream timeout is disabled after launch. The
Send stream is followed on that loop — ``launch`` does not wait for it — and
its lines go to the process log.

``cursor_sdk`` is imported lazily so the FE, the wire tests, and the manager's own
logic can all import this module without the SDK installed.
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import contextlib
import inspect
import logging
import os
import re
import subprocess
import threading
from collections.abc import Callable, Iterable
from typing import Any, Mapping, Optional

from samdesk_contracts import (
    AgentError,
    AgentRunError,
    AgentStartupError,
    RunHandle,
    RunStatus,
    get_secret,
    repo_name_from_url,
)
from samdesk_contracts.factory import prompt_payload
from samdesk_contracts.human_gate import resolve_github_token, resolve_issue_pictures
from samdesk_contracts.trace import TraceFile
from samdesk_contracts.wire._fields import parse_pictures
from samdesk_contracts.wire import cloud as wire
from samdesk_contracts.wire.factory import (
    ModelProviderError,
    model_for_provider,
    model_selection,
    normalize_status,
)

from CloudFactoryManager.transcript import Transcript

log = logging.getLogger("CursorCloudFactory.runtime")

DEFAULT_MODEL = wire.DEFAULT_MODEL
# First remote head that exists, in this order, is the clone base. An empty
# order ref does not assume ``dev`` is present.
BASE_BRANCH_CANDIDATES = ("dev", "agents", "master", "main")
_LS_REMOTE_TIMEOUT_SEC = 30
# One SDK call (bridge launch, repo list, create, send, list_runs, cancel) may
# take this long before the manager thread gives up on it. Streams (Send,
# ObserveRun) are not bounded here; they run on the loop, not under ``_run``.
SDK_CALL_TIMEOUT_SEC = 120.0
# ``cancel`` returns only when no run of the agent is live. Cursor can take a
# moment to show a cancel, so it lists the runs again up to this many times, this
# many seconds apart, before it reports the agent as still running.
CANCEL_VERIFY_CHECKS = 3
CANCEL_VERIFY_SEC = 1.0
# Steps a launch can chain under one ``_run``: bridge, create, send, clean-up.
_LAUNCH_STEPS = 4


class SdkCallTimeout(AgentRunError):
    """An SDK call did not answer within the call limit and was cancelled."""

# Cloud agents run unattended, so the prompt has to carry what a person would
# otherwise supply in review: stay small, and leave the branch in a state a
# reviewer can read in one sitting.
CLOUD_PROMPT = """{instructions}

Keep this change small and self-contained. Touch only what the task needs, do \
not reformat unrelated code, and do not add dependencies. Write a commit message \
that says what changed and why, titled: {title}"""


def prompt_for(*, instructions: str, title: str) -> str:
    return CLOUD_PROMPT.format(instructions=instructions.strip(), title=title.strip())


_GITHUB_HTTPS = re.compile(
    r"^https?://(?:www\.)?github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)
_GITHUB_SSH = re.compile(
    r"^git@github\.com:([^/]+)/([^/]+?)(?:\.git)?/?$",
    re.IGNORECASE,
)
_GITHUB_SLUG = re.compile(r"^([\w.-]+)/([\w.-]+)$")


def canonical_github_repo(repo_url: str) -> tuple[str, str]:
    """``(clone_url, name)``. ``name`` is the repo, never ``owner/name``.

    Cursor's validation errors print GitHub's nameWithOwner
    (``SamJBoyer/SMOKETESTREPO``). SamDesk identifies the
    same repo as ``SMOKETESTREPO`` — the last path segment.
    """
    text = str(repo_url).strip()
    match = _GITHUB_HTTPS.match(text) or _GITHUB_SSH.match(text)
    if match is None and "://" not in text and not text.startswith("git@"):
        match = _GITHUB_SLUG.match(text)
    if match is not None:
        owner, repo = match.group(1), match.group(2)
        if repo.endswith(".git"):
            repo = repo[: -len(".git")]
        return f"https://github.com/{owner}/{repo}", repo
    return text, repo_name_from_url(text)


def github_repo_key(repo_url: str) -> str:
    """Canonical clone URL, lowercased, so listing and the order compare equal."""
    url, _name = canonical_github_repo(repo_url)
    return url.lower().rstrip("/")


def listed_repo_urls(listed: Any) -> list[str]:
    """Pull clone URLs out of whatever shape ``repositories.list`` returned."""
    if listed is None:
        return []
    if isinstance(listed, (str, bytes)):
        text = str(listed).strip()
        return [text] if text else []
    items: Any = listed
    for attr in ("repositories", "repos", "items", "data"):
        inner = getattr(listed, attr, None)
        if inner is not None and not isinstance(inner, (str, bytes)):
            items = inner
            break
    if isinstance(items, dict):
        items = items.values()
    try:
        rows = list(items)
    except TypeError:
        rows = [items]
    urls: list[str] = []
    for item in rows:
        if item is None:
            continue
        if isinstance(item, str):
            if item.strip():
                urls.append(item.strip())
            continue
        url = _first_attr(
            item, "url", "clone_url", "cloneUrl", "html_url", "htmlUrl", "repo_url", "repoUrl"
        )
        if url:
            urls.append(url)
    return urls


def repo_is_connected(repo_url: str, listed_urls: list[str]) -> bool:
    want = github_repo_key(repo_url)
    return any(github_repo_key(url) == want for url in listed_urls)


def unavailable_repo_message(*, repo_url: str, listed: list[str]) -> str:
    """What to log when Cursor cannot see the repo. Never blame the branch."""
    if not listed:
        return (
            f"repo {repo_url} is not available to Cursor cloud agents: "
            "Cursor returned an empty repository list. The GitHub app is not "
            "connected to the account behind CURSOR_API_KEY — this is not a "
            "missing-branch problem."
        )
    return (
        f"repo {repo_url} is not connected to Cursor for this account. "
        f"Cursor listed {len(listed)} other "
        f"repositor{'y' if len(listed) == 1 else 'ies'}, but not this one. "
        "Connect the GitHub app to this repo, then retry — this is not a "
        "missing-branch problem."
    )


_BRANCH_VERIFY = "failed to verify existence of branch"
_BRANCH_VERIFY_HINT = (
    "Cursor reports this for any branch, including the repository's real "
    "default, when the repo is not connected to the GitHub app for "
    "CURSOR_API_KEY. Connect the repo in Cursor before changing the ref."
)
_LISTING_UNSUPPORTED = object()


def choose_base_branch(heads: Iterable[str], *, repo_url: str = "") -> str:
    """First of ``dev``, ``agents``, ``master``, ``main`` present in ``heads``.

    Anything else is not a base. Missing all four is a startup failure: the
    factory does not assume ``dev``.
    """
    present = {str(name).strip() for name in heads if str(name).strip()}
    for name in BASE_BRANCH_CANDIDATES:
        if name in present:
            return name
    where = f" on {repo_url}" if repo_url else ""
    tried = ", ".join(BASE_BRANCH_CANDIDATES)
    raise AgentStartupError(
        f"No base branch found{where}. Tried {tried}; "
        "none of those branches exist on the remote."
    )


def _github_ls_remote_header(token: str) -> str:
    """Basic auth that GitHub's git HTTP endpoint accepts.

    ``Authorization: Bearer`` is answered with HTTP 401 and a Basic challenge.
    Git then tries to prompt, and ``GIT_TERMINAL_PROMPT=0`` turns that into
    ``could not read Username`` before any branch list comes back. A PAT is
    the password; the username is ``x-access-token``.
    """
    blob = base64.b64encode(f"x-access-token:{token}".encode()).decode("ascii")
    return f"Authorization: Basic {blob}"


def fetch_remote_head_names(repo_url: str) -> set[str]:
    """Which of the base candidates exist on ``repo_url``.

    One ``git ls-remote --heads`` asks for those four refs. A GitHub token, when
    set, is sent as Basic auth so a private repo can answer. The token is not
    placed in the URL and is stripped if git echoes it.
    """
    url, _name = canonical_github_repo(repo_url)
    refs = [f"refs/heads/{name}" for name in BASE_BRANCH_CANDIDATES]
    cmd = ["git", "-c", "credential.helper="]
    token = resolve_github_token()
    header = ""
    if token and url.startswith("https://github.com/"):
        header = _github_ls_remote_header(token)
        cmd += ["-c", f"http.extraheader={header}"]
    cmd += ["ls-remote", "--heads", url, *refs]
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=_LS_REMOTE_TIMEOUT_SEC,
            check=False,
            env=env,
        )
    except FileNotFoundError as exc:
        raise AgentStartupError(
            f"Could not list branches on {url}: git is not installed"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise AgentStartupError(
            f"Could not list branches on {url}: git ls-remote timed out"
        ) from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "git ls-remote failed").strip()
        if token:
            detail = detail.replace(token, "***")
        if header:
            detail = detail.replace(header.rsplit(" ", 1)[-1], "***")
        raise AgentStartupError(f"Could not list branches on {url}: {detail}")
    return _head_names_from_ls_remote(result.stdout)


def _head_names_from_ls_remote(stdout: str) -> set[str]:
    names: set[str] = set()
    prefix = "refs/heads/"
    for line in stdout.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        ref = parts[-1]
        if ref.startswith(prefix):
            names.add(ref[len(prefix) :])
    return names


def resolve_starting_ref(
    repo_url: str,
    ref: str = "",
    *,
    logger: Optional[logging.Logger] = None,
) -> str:
    """Branch a cloud agent clones. An explicit ``ref`` is used as given.

    An empty ``ref`` is the first of ``dev``, ``agents``, ``master``, ``main``
    that exists on the remote. The chosen name is logged. None of those heads
    is a startup failure. ``logger`` is the caller's runtime logger so a
    CursorRemoteFactory launch is tagged ``CursorRemoteFactory.runtime``.
    """
    explicit = str(ref or "").strip()
    if explicit:
        return explicit
    url, _name = canonical_github_repo(repo_url)
    chosen = choose_base_branch(fetch_remote_head_names(url), repo_url=url)
    (logger or log).info(
        "Selected base branch %s for %s (priority %s)",
        chosen,
        url,
        " → ".join(BASE_BRANCH_CANDIDATES),
    )
    return chosen


def cloud_launch_options(
    *,
    repo_url: str,
    auto_pr: bool = True,
    ref: str = "",
    machine: str = "",
    logger: Optional[logging.Logger] = None,
) -> dict[str, Any]:
    """Kwargs for ``CloudAgentOptions``. ``repos`` must be ``{url, ...}`` mappings.

    ``CloudAgentOptions.to_json()`` calls ``dict(repo)`` on each entry. A bare
    URL string is a sequence of characters, which raises
    ``dictionary update sequence element #0 has length 1; 2 is required``.
    ``ref`` belongs on the repo as ``startingRef``, not on the options object.
    An empty ``ref`` is resolved with :func:`resolve_starting_ref`.

    A ``[validation_error] Failed to verify existence of branch`` here is not
    about the ref: Cursor reports it for any branch, including the repository's
    real default, when the repo is not connected to the account behind
    ``CURSOR_API_KEY``. ``launch`` asks Cursor which repos it can see before
    calling this, so that case fails as a GitHub-app problem rather than
    "Could not list branches" or a missing branch.

    ``machine`` sets ``env.type`` to ``machine`` so tool calls run on that
    self-hosted worker. Omit it for a Cursor-hosted VM.
    """
    url, _name = canonical_github_repo(repo_url)
    repo: dict[str, Any] = {
        "url": url,
        "startingRef": resolve_starting_ref(url, ref, logger=logger),
    }
    options: dict[str, Any] = {
        "repos": [repo],
        # Unattended runs must not page a human, and a run with no PR is a
        # branch nobody will ever find again.
        "auto_create_pr": bool(auto_pr),
        "skip_reviewer_request": True,
    }
    # A named machine routes tool calls onto a self-hosted worker. Cursor
    # still runs the agent loop, so the id stays ``bc-`` and the PR path
    # is the same. Empty means a Cursor-hosted VM.
    name = str(machine).strip()
    if name:
        try:
            from cursor_sdk import CloudEnvironment
        except ImportError as exc:
            raise AgentStartupError(
                "cursor-sdk is not installed in this environment"
            ) from exc
        options["env"] = CloudEnvironment(type="machine", name=name)
    return options


async def _bounded(awaitable: Any) -> Any:
    """Await one SDK step for at most ``SDK_CALL_TIMEOUT_SEC``.

    A hang raises ``TimeoutError`` from inside the coroutine, where launch's own
    handlers still run (``send`` times out, the half-started agent is cancelled).
    """
    limit = SDK_CALL_TIMEOUT_SEC
    try:
        return await asyncio.wait_for(awaitable, limit)
    except asyncio.TimeoutError:
        raise TimeoutError(f"Cursor SDK call timed out after {limit:g}s") from None


def _provider_already_stopped(run: Any) -> str:
    """The provider status when ``run`` is already terminal, else ``""``.

    cursor-sdk treats ``finished``, ``error``, ``cancelled``, and ``expired``
    as terminal. ``AsyncRun.cancel`` raises before the RPC, and
    ``client.cancel_run`` answers HTTP 400 ``[run_not_cancellable]`` (1.3:
    "Run is already finished"). There is no VM left to stop, so a retry
    never lands.
    """
    if run is None:
        return ""
    raw = _first_attr(run, "status", "state")
    status = normalize_status(raw)
    if status in {
        wire.STATUS_FINISHED,
        wire.STATUS_ERROR,
        wire.STATUS_CANCELLED,
    }:
        return raw or status
    return ""


def _cancel_refused(exc: BaseException) -> bool:
    """True when Cursor rejected the stop because the run is already done."""
    current: BaseException | None = exc
    for _ in range(4):
        if current is None:
            return False
        text = " ".join(
            part
            for part in (
                str(current),
                str(getattr(current, "code", "") or ""),
                str(getattr(current, "message", "") or ""),
            )
            if part
        ).lower()
        if (
            "run_not_cancellable" in text
            or "already finished" in text
            or "already in terminal" in text
            or "cancel is not applicable" in text
        ):
            return True
        current = current.__cause__
    return False


def _first_attr(obj: Any, *names: str) -> str:
    """Read the first attribute that exists, camelCase or snake_case.

    The SDK is young enough that both spellings appear across versions, and a
    dispatcher that missed a PR URL over a capital letter would look broken in a
    way that takes an hour to find.
    """
    for name in names:
        value = getattr(obj, name, None)
        if value:
            return str(value)
        if isinstance(obj, dict) and obj.get(name):
            return str(obj[name])
    return ""


class CursorCloudFactory:
    """Launch and follow Cursor cloud agents."""

    log_name = "CursorCloudFactory.runtime"

    def __init__(
        self, *, api_key: Optional[str] = None, model: str = DEFAULT_MODEL
    ) -> None:
        self.log = logging.getLogger(self.log_name)
        self.api_key = (
            api_key if api_key is not None else get_secret("CURSOR_API_KEY") or None
        )
        self.model = (model or DEFAULT_MODEL).strip() or DEFAULT_MODEL
        self._client: Any = None
        self._client_lock: Optional[asyncio.Lock] = None
        self._call_timeout = SDK_CALL_TIMEOUT_SEC
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._loop_thread: Optional[threading.Thread] = None
        self._follows: dict[str, asyncio.Task[Any]] = {}
        self._run_open: Optional[Callable[[str], bool]] = None
        self._on_agent: Optional[Callable[[str, str], None]] = None
        # Observe retries and the conversation fallback. Tests shrink these.
        self.transcript_retry_sec = 2.0
        self.transcript_poll_sec = 3.0
        self.cancel_verify_sec = CANCEL_VERIFY_SEC

    # --- launching ---

    def launch(self, order: Mapping[str, Any]) -> RunHandle:
        """Start a cloud agent for one parsed WORK order.

        Cursor mints the id. The manager's ``bind_on_agent`` hook runs as soon
        as that id exists, before the prompt is accepted, so a crash while
        ``send`` is in flight still leaves a ``CLOUDRUN`` row.
        """
        repo_url = str(order["repo_url"])
        instructions = str(order["instructions"])
        title = str(order["title"])
        auto_pr = bool(order.get("auto_pr", True))
        ref = str(order.get("ref") or "")
        pictures = parse_pictures(order.get("pictures"))

        url, name = canonical_github_repo(repo_url)
        if pictures:
            pictures, dropped = resolve_issue_pictures(
                pictures,
                repo_url=url,
                issue=str(order.get("issue") or ""),
            )
            for raw in dropped:
                self.log.warning("Omitting picture Cursor cannot fetch: %s", raw)
        machine = str(order.get("machine") or "").strip()
        chosen = str(
            order.get("who") or order.get("model") or self.model
        ).strip() or DEFAULT_MODEL
        try:
            # An Anthropic id is not a Cursor model. Refuse it here rather
            # than hand it to Cursor; ``cursor:`` and bare ids pass.
            chosen = model_for_provider(chosen, "cursor") or DEFAULT_MODEL
        except ModelProviderError as exc:
            raise AgentStartupError(str(exc)) from exc
        try:
            # Repository list before ``git ls-remote``. A private repo with no
            # token otherwise dies as "Could not list branches" and never says
            # the GitHub app is not connected. The same check is what used to
            # stop a 15s VM boot that then blamed a missing branch.
            self._run(self._confirm_repo_connected(url))
            CloudAgentOptions = self._options_cls()
            options = cloud_launch_options(
                repo_url=url,
                auto_pr=auto_pr,
                ref=ref,
                machine=machine,
                logger=self.log,
            )
            self.log.info(
                "Launching cloud agent model=%s name=%s url=%s ref=%s%s",
                chosen,
                name,
                url,
                options["repos"][0]["startingRef"],
                f" machine={machine}" if machine else "",
            )
            return self._run_launch(
                self._async_launch(
                    model=chosen,
                    cloud=CloudAgentOptions(**options),
                    instructions=instructions,
                    title=title,
                    repo_url=url,
                    pictures=pictures,
                    repo_checked=True,
                    trace_fields={
                        "graph": str(order.get("graph") or ""),
                        "issue": str(order.get("issue") or "").strip().lstrip("#"),
                        "order_id": str(order.get("order_id") or ""),
                        "repo_url": url,
                        "title": title,
                        "model": chosen,
                    },
                ),
            )
        except SdkCallTimeout as exc:
            raise AgentStartupError(str(exc)) from exc
        except AgentError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._startup_error(exc, "cloud agent could not be created") from exc

    async def _confirm_repo_connected(self, repo_url: str) -> None:
        """Ask Cursor whether it can see ``repo_url`` before any branch lookup."""
        if not repo_url:
            return
        client = await self._ensure_client()
        await self._ensure_repo_connected(client, repo_url)

    async def _async_launch(
        self,
        *,
        model: str,
        cloud: Any,
        instructions: str,
        title: str,
        repo_url: str = "",
        pictures: Optional[list[Any]] = None,
        repo_checked: bool = False,
        trace_fields: Optional[Mapping[str, str]] = None,
    ) -> RunHandle:
        try:
            client = await _bounded(self._ensure_client())
        except TimeoutError as exc:
            raise AgentStartupError(f"Cursor bridge did not start: {exc}") from exc
        # ``launch`` already asked. A direct caller still has to.
        if repo_url and not repo_checked:
            await self._ensure_repo_connected(client, repo_url)
        try:
            agent = await _bounded(
                client.agents.create(
                    model=model_selection(model) or model,
                    api_key=self.api_key,
                    # Always explicit: with neither runtime set the SDK quietly runs
                    # locally, which would run a "cloud" job on this machine.
                    cloud=cloud,
                )
            )
        except Exception as exc:  # noqa: BLE001
            raise self._startup_error(exc, "cloud agent could not be created") from exc

        agent_id = _first_attr(agent, "agent_id", "agentId", "id")
        if not agent_id:
            raise AgentStartupError("Cursor returned an agent with no id")
        self._notify_agent(agent_id, "")

        try:
            text = prompt_for(instructions=instructions, title=title)
            if pictures:
                text += (
                    "\n\nReference images are attached. Use them as visual context."
                )
            run = await _bounded(agent.send(prompt_payload(text, pictures or ())))
        except Exception as exc:  # noqa: BLE001
            # The agent exists but has no work: stop the run rather than leaving
            # a billable VM behind. ``close()`` only drops the local handle.
            await self._quiet_cancel(agent)
            raise self._startup_error(exc, f"agent {agent_id} would not accept work")

        run_id = _first_attr(run, "id", "run_id", "runId")
        self._notify_agent(agent_id, run_id)
        self.log.info("Cloud agent %s running (run=%s)", agent_id, run_id or "?")
        header = dict(trace_fields or {})
        trace = TraceFile.open(
            agent_id, graph=header.get("graph", ""), issue=header.get("issue", "")
        )
        trace.write(
            "run", run_id=run_id, prompt=text, pictures=len(pictures or ()), **header
        )
        self.log.info("Cloud agent %s trace %s", agent_id, trace.path)
        # The Send stream stays open for the life of the VM. Waiting on it
        # here would hold the manager thread until the agent finished.
        self._schedule_follow(
            agent_id,
            Transcript(self, agent_id, run_id, trace).follow_send(agent, run),
        )
        return RunHandle(run_key=agent_id, run_id=run_id)

    async def _ensure_repo_connected(self, client: Any, repo_url: str) -> None:
        """Fail before create() when Cursor cannot see the repo at all.

        An empty list is the GitHub app, not a missing branch. Asking first is
        what stops a 15-second boot from dying with a branch-verification error.
        """
        listed = await self._async_list_connected_repos(client)
        if listed is None:
            return
        if repo_is_connected(repo_url, listed):
            self.log.info(
                "Cursor lists %s (%d connected repo(s))", repo_url, len(listed)
            )
            return
        raise AgentStartupError(
            unavailable_repo_message(repo_url=repo_url, listed=listed)
        )

    async def _async_list_connected_repos(self, client: Any) -> Optional[list[str]]:
        """Clone URLs this account can launch against, or None if we cannot ask."""
        try:
            listed = await self._async_fetch_repo_listing(client)
        except Exception as exc:  # noqa: BLE001
            raise self._startup_error(
                exc, "could not list Cursor repositories"
            ) from exc
        if listed is _LISTING_UNSUPPORTED:
            return None
        return listed_repo_urls(listed)

    async def _async_fetch_repo_listing(self, client: Any) -> Any:
        lister = getattr(client, "list_repositories", None)
        if callable(lister):
            return await self._call_lister(lister)
        repos = getattr(client, "repositories", None)
        method = getattr(repos, "list", None) if repos is not None else None
        if callable(method):
            return await self._call_lister(method)
        return _LISTING_UNSUPPORTED

    async def _call_lister(self, method: Any) -> Any:
        try:
            result = method(api_key=self.api_key) if self.api_key else method()
        except TypeError:
            result = method()
        if asyncio.iscoroutine(result):
            return await result
        return result

    # --- following ---

    def poll(self, run_key: str) -> RunStatus:
        """Where the run is now. Reattaches by id, so a restart loses nothing.

        The question goes to the run, not the agent. ``agents.get`` answers with
        ``SDKAgentInfo``, whose ``status`` is ``None`` for a cloud agent and
        which carries no pull request anywhere — polling it reports ``running``
        forever, so the manager never sees a PR URL and cannot hand the run off
        to GitHub. The run carries both, and the PR lives under ``git.branches``.

        A PR URL is a kill switch for the VM, not a SamDesk done flag. Some SDK
        versions never go terminal; mapping that URL (or SDK ``finished`` /
        ``completed`` / ``success``) onto ``STATUS_FINISHED`` would publish a
        success ``CLOUDFINISHED`` and drop the run while Cursor kept writing.
        ``provider_finished`` keeps that SDK word. A fix ordered onto a branch
        that already has a pull request needs it: the URL is already there,
        and finished with no new URL is the fix landing, not a failed run.
        """
        try:
            run = self._run(self._async_latest_run(run_key))
        except AgentError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AgentRunError(f"Could not read agent {run_key}: {exc}") from exc
        if run is None:
            # Created, but Cursor has not opened a run for it yet.
            return RunStatus(status=wire.STATUS_RUNNING, result="", detail="")
        status = normalize_status(_first_attr(run, "status", "state"))
        pr_url = self._pr_url(run)
        provider_finished = status == wire.STATUS_FINISHED
        if status == wire.STATUS_FINISHED:
            # Never write SamDesk finished from a PR URL or from SDK success.
            # With a PR the manager hands off and cancels the VM; without one
            # the run is gone and produced nothing, which is an error.
            # ``provider_finished`` is the exception a merge-fix reads.
            status = wire.STATUS_RUNNING if pr_url else wire.STATUS_ERROR
        return RunStatus(
            status=status,
            result=pr_url,
            detail=_first_attr(run, "error", "message"),
            provider_finished=provider_finished,
        )

    def cancel(self, run_key: str) -> list[str]:
        """Stop the agent: cancel every live run, and return only once none is.

        Returns the ids of the runs it had to cancel (empty when every run was
        already over). Raises ``AgentRunError`` while a run may still be live, so
        a caller never reports an agent finished that can still push.
        """
        try:
            return self._run(self._async_cancel(run_key))
        except AgentError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AgentRunError(
                f"Cursor agent {run_key} cannot be cancelled: {exc}"
            ) from exc

    async def _async_latest_run(self, agent_id: str) -> Any:
        """The agent's newest run, or ``None`` before Cursor has opened one.

        ``runtime="cloud"`` is required: without it the SDK looks the id up in
        the local run store and raises ``AgentNotFoundError`` for an agent that
        plainly exists. ``get_run`` is not an option either — it answers
        ``Run <id> not found`` for cloud runs.
        """
        runs = await self._async_list_runs(agent_id)
        if not runs:
            return None
        return max(runs, key=lambda run: str(getattr(run, "created_at", "") or ""))

    async def _async_list_runs(self, agent_id: str) -> list[Any]:
        """Every run Cursor has for this agent (``runtime="cloud"``, see above)."""
        client = await self._ensure_client()
        listed = await client.list_runs(
            agent_id, runtime="cloud", api_key=self.api_key
        )
        try:
            return list(listed or [])
        except TypeError:
            return []

    def _log_runs(self, agent_id: str, runs: list[Any], *, check: str) -> None:
        """One line per check: agent id, then every run id with its status.

        With this line at handoff and at each later check, a run that was
        never cancelled, one that was already over when cancel ran, and one that
        started afterwards can be told apart in the log.
        """
        shown = ", ".join(
            f"{_first_attr(run, 'id', 'run_id', 'runId') or '?'}="
            f"{_first_attr(run, 'status', 'state') or '?'}"
            for run in runs
        )
        self.log.info(
            "Cloud agent %s runs at %s: %s", agent_id, check, shown or "none"
        )

    async def _async_cancel(self, run_key: str) -> list[str]:
        """Stop the agent: cancel every live run, then confirm none is left.

        ``AsyncAgent.close`` does not stop anything. In cursor-sdk 1.5.5 there
        is no call that ends an agent, and an agent can hold several runs (one
        that ended after opening the PR does not stop a later one). So all
        runs are listed, every live one is cancelled with ``client.cancel_run(
        run_id, agent_id=...)`` (or ``AsyncRun.cancel()`` when the client has
        no ``cancel_run``), and the runs are listed again until none is live.
        Raises ``AgentRunError`` if a run is still live after the checks.
        """
        client = await self._ensure_client()
        runs = await self._async_list_runs(run_key)
        self._log_runs(run_key, runs, check="stop")
        if not runs:
            # Nothing to target: say so rather than call it stopped.
            await self._stop_run(client, run_key, None)
            return []
        live = [run for run in runs if not _provider_already_stopped(run)]
        if not live:
            self.log.info("Cloud agent %s already stopped: no live run", run_key)
            return []
        cancelled: list[str] = []
        for attempt in range(CANCEL_VERIFY_CHECKS):
            for run in live:
                run_id = _first_attr(run, "id", "run_id", "runId")
                await self._stop_run(client, run_key, run)
                if run_id and run_id not in cancelled:
                    cancelled.append(run_id)
            if attempt:
                await asyncio.sleep(self.cancel_verify_sec)
            runs = await self._async_list_runs(run_key)
            self._log_runs(run_key, runs, check=f"verify {attempt + 1}")
            live = [run for run in runs if not _provider_already_stopped(run)]
            if not live:
                return cancelled
        ids = ", ".join(
            _first_attr(run, "id", "run_id", "runId") or "?" for run in live
        )
        raise AgentRunError(
            f"Cursor agent {run_key} still has live run(s) after cancel: {ids}"
        )

    async def _stop_run(self, client: Any, agent_id: str, run: Any) -> None:
        """Send CancelRun for ``run``. Never treats ``agent.close`` as a stop.

        A run Cursor has already finished, failed, or cancelled is not still
        billing. Calling cancel on it raises, and the manager would retry that
        forever while the live hash kept the order in the running column.
        That stop counts as done.
        """
        stopped = _provider_already_stopped(run)
        if stopped:
            self.log.info(
                "Cloud agent %s already %s; cancel is not applicable",
                agent_id,
                stopped,
            )
            return
        try:
            await self._send_cancel(client, agent_id, run)
        except AgentRunError:
            raise
        except Exception as exc:  # noqa: BLE001 — a finished run is not a failure
            if _cancel_refused(exc):
                self.log.info("Cloud agent %s already stopped: %s", agent_id, exc)
                return
            raise

    async def _send_cancel(self, client: Any, agent_id: str, run: Any) -> None:
        """CancelRun for ``run``, or the run's own ``cancel`` when that is all."""
        run_id = _first_attr(run, "id", "run_id", "runId") if run is not None else ""
        method = getattr(client, "cancel_run", None)
        if run_id and callable(method):
            result = method(run_id, agent_id=agent_id)
            if asyncio.iscoroutine(result):
                await result
            self.log.info(
                "Cancelled cloud agent %s (run=%s) via cancel_run()", agent_id, run_id
            )
            return
        cancel = getattr(run, "cancel", None) if run is not None else None
        if callable(cancel):
            result = cancel()
            if asyncio.iscoroutine(result):
                await result
            self.log.info("Cancelled cloud agent %s via cancel()", agent_id)
            return
        raise AgentRunError(f"Cursor agent {agent_id} cannot be cancelled")

    # --- models ---

    def models(self) -> list[str]:
        """Model ids the account can use, for the CLI.

        Empty on any failure: an unreachable model list is a cosmetic problem,
        and hardcoding ids is how a combo ends up offering models that were
        retired months ago.
        """
        try:
            return self._run(self._async_models())
        except Exception:  # noqa: BLE001
            self.log.debug("Could not list models", exc_info=True)
            return []

    async def _async_models(self) -> list[str]:
        client = await self._ensure_client()
        listed = await client.models.list(api_key=self.api_key)
        raw = getattr(listed, "models", None) or listed
        names: list[str] = []
        for item in raw or []:
            name = item if isinstance(item, str) else _first_attr(item, "id", "name")
            if name:
                names.append(str(name))
        return names

    # --- plumbing ---

    def _options_cls(self) -> Any:
        try:
            from cursor_sdk import CloudAgentOptions
        except ImportError as exc:
            raise AgentStartupError(
                "cursor-sdk is not installed in this environment"
            ) from exc
        return CloudAgentOptions

    async def _ensure_client(self) -> Any:
        if self._client is not None:
            return self._client
        # Created here, on the SDK loop, with no await before the assignment:
        # every caller shares it. Without the lock, two callers could both see
        # ``None`` while ``launch_bridge`` is awaited and start two bridges.
        lock = getattr(self, "_client_lock", None)
        if lock is None:
            lock = self._client_lock = asyncio.Lock()
        async with lock:
            if self._client is not None:
                return self._client
            return await self._launch_client()

    async def _launch_client(self) -> Any:
        try:
            from cursor_sdk.asyncio import AsyncClient
        except ImportError as exc:
            raise AgentStartupError(
                "cursor-sdk is not installed in this environment"
            ) from exc
        # ``launch_bridge`` has no ``stream_timeout`` (cursor-sdk 1.0.32).
        # ``client_timeout=None`` would disable unary calls too, and poll
        # needs those to time out. Disable only the stream cap, in place,
        # so this client still owns the bridge subprocess.
        kwargs: dict[str, Any] = {"workspace": os.getcwd()}
        parameters = inspect.signature(AsyncClient.launch_bridge).parameters
        if "stream_timeout" in parameters:
            kwargs["stream_timeout"] = None
        client = await AsyncClient.launch_bridge(**kwargs)
        transport = getattr(client, "_transport", None)
        if transport is not None and hasattr(transport, "stream_timeout"):
            transport.stream_timeout = None
        self._client = client
        return self._client

    def _ensure_loop(self) -> None:
        if self._loop is not None:
            return
        loop = asyncio.new_event_loop()
        ready = threading.Event()

        def _run_forever() -> None:
            asyncio.set_event_loop(loop)
            ready.set()
            loop.run_forever()

        thread = threading.Thread(
            target=_run_forever,
            name="cloud-factory-sdk",
            daemon=True,
        )
        thread.start()
        if not ready.wait(timeout=5):
            raise AgentStartupError("SDK event loop failed to start")
        self._loop = loop
        self._loop_thread = thread

    def _run(self, coro: Any) -> Any:
        """Run ``coro`` on the SDK loop and wait for it, but not forever.

        The manager has one thread. An SDK call that never answers (a hung
        bridge, a ``create`` or ``cancel`` that never returns) would stop every
        order and every run poll behind it. After the call limit
        (``SDK_CALL_TIMEOUT_SEC`` unless ``_limited`` widened or narrowed it)
        the coroutine is cancelled and ``SdkCallTimeout`` (an ``AgentRunError``)
        is raised. ``launch`` re-raises it as ``AgentStartupError``.
        """
        self._ensure_loop()
        assert self._loop is not None
        limit = self._call_timeout
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout=limit)
        except concurrent.futures.TimeoutError as exc:
            if future.done():
                raise  # the coroutine itself raised a TimeoutError
            future.cancel()
            raise SdkCallTimeout(
                f"Cursor SDK call timed out after {limit:g}s"
            ) from exc

    def _run_launch(self, coro: Any) -> Any:
        """``_run`` for the whole launch: bridge, create, send and clean-up.

        Each of those steps is bounded on its own (``_bounded``) so a hung
        ``send`` is cancelled from inside; this wider limit is only the backstop.
        """
        with self._limited(SDK_CALL_TIMEOUT_SEC * _LAUNCH_STEPS):
            return self._run(coro)

    @contextlib.contextmanager
    def _limited(self, seconds: float):
        """Use ``seconds`` as the ``_run`` limit inside the block.

        Only the manager thread calls ``_run``, so one attribute is enough.
        """
        before = self._call_timeout
        self._call_timeout = float(seconds)
        try:
            yield
        finally:
            self._call_timeout = before

    def bind_on_agent(self, callback: Optional[Callable[[str, str], None]]) -> None:
        """Register ``(agent_id, run_id)`` the moment Cursor mints the agent.

        ``run_id`` is empty until the prompt is accepted. The manager writes
        ``queued`` for that first call and ``running`` for the second. ``None``
        clears the hook so a later launch cannot reuse the previous order.
        """
        self._on_agent = callback

    def _notify_agent(self, agent_id: str, run_id: str) -> None:
        hook = self._on_agent
        if hook is None:
            return
        hook(str(agent_id), str(run_id or ""))

    def bind_run_open(self, predicate: Callable[[str], bool]) -> None:
        """How a dead stream tells a live run from one already handed off.

        The manager passes a read of ``CLOUDRUN``. A stream that ends after
        the first PR URL is the VM closing, not a launch failure.
        """
        self._run_open = predicate

    def transcript_open(self, agent_id: str) -> bool:
        predicate = self._run_open
        if predicate is None:
            return True
        try:
            return bool(predicate(agent_id))
        except Exception:  # noqa: BLE001 — a bad read must not drop the transcript
            self.log.debug("Could not tell if %s is still open", agent_id, exc_info=True)
            return True

    def follow(self, agent_id: str, run_id: str) -> None:
        """Resume a transcript for a ``CLOUDRUN`` that outlived this process.

        One task per agent. A task already following this id is left alone.
        The resume cursor stays in the task; a restart has none, so the first
        block is marked as a replay.
        """
        agent_id = str(agent_id or "").strip()
        run_id = str(run_id or "").strip()
        if not agent_id or not run_id:
            return
        self._ensure_loop()
        assert self._loop is not None

        def _start() -> None:
            current = self._follows.get(agent_id)
            if current is not None and not current.done():
                return
            self._schedule_follow(
                agent_id,
                Transcript(
                    self, agent_id, run_id, TraceFile.open(agent_id)
                ).follow_saved(),
            )

        self._loop.call_soon_threadsafe(_start)

    def _schedule_follow(self, agent_id: str, coro: Any) -> None:
        current = self._follows.get(agent_id)
        if current is not None and not current.done():
            coro.close()
            return
        task = asyncio.create_task(coro, name=f"cloud-transcript-{agent_id}")
        self._follows[agent_id] = task

        def _done(finished: asyncio.Task[Any]) -> None:
            if finished.cancelled():
                return
            exc = finished.exception()
            if exc is not None:
                self.log.warning("Transcript follow for %s stopped: %s", agent_id, exc)

        task.add_done_callback(_done)

    def close(self) -> None:
        async def _shutdown() -> None:
            tasks = [task for task in self._follows.values() if not task.done()]
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.wait(tasks, timeout=2)
            self._follows.clear()
            client = self._client
            self._client = None
            if client is None:
                return
            closer = getattr(client, "aclose", None) or getattr(client, "close", None)
            if callable(closer):
                result = closer()
                if asyncio.iscoroutine(result):
                    await result

        try:
            if self._loop is not None and (self._client is not None or self._follows):
                self._run(_shutdown())
        except Exception:  # noqa: BLE001
            self.log.debug("SDK client close failed", exc_info=True)
            self._client = None
        # A lock belongs to the loop it was first used on; the next loop gets its own.
        self._client_lock = None
        loop = self._loop
        thread = self._loop_thread
        self._loop = None
        self._loop_thread = None
        if loop is None:
            return
        try:
            loop.call_soon_threadsafe(loop.stop)
        except Exception:  # noqa: BLE001
            pass
        if thread is not None:
            thread.join(timeout=5)
        try:
            loop.close()
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _pr_url(run: Any) -> str:
        """The pull request a run opened, from ``run.git.branches[*].pr_url``."""
        git = getattr(run, "git", None)
        for branch in getattr(git, "branches", None) or ():
            url = _first_attr(branch, "pr_url", "prUrl")
            if url:
                return url
        for holder in (run, getattr(run, "target", None), getattr(run, "pr", None)):
            if holder is None:
                continue
            url = _first_attr(holder, "pr_url", "prUrl", "url", "html_url")
            if "/pull/" in url:
                return url
        return ""

    @staticmethod
    def _startup_error(exc: Exception, context: str) -> AgentError:
        """Keep Cursor's retry hints, which decide whether a retry is safe."""
        retryable = bool(getattr(exc, "is_retryable", False))
        retry_after = getattr(exc, "retry_after", None)
        message = getattr(exc, "message", None) or str(exc)
        if _BRANCH_VERIFY in str(message).lower():
            message = f"{message}. {_BRANCH_VERIFY_HINT}"
        return AgentStartupError(
            f"{context}: {message}",
            retryable=retryable,
            retry_after=retry_after,
        )

    async def _quiet_cancel(self, agent: Any) -> None:
        """Best-effort stop after ``create`` succeeded and ``send`` did not.

        Same rule as ``_async_cancel``: ``close()`` leaves the VM running.
        A failure here must not hide the startup error the caller raises.
        """
        agent_id = _first_attr(agent, "agent_id", "agentId", "id")
        if not agent_id:
            return
        try:
            client = await _bounded(self._ensure_client())
            run = await _bounded(self._async_latest_run(agent_id))
            await _bounded(self._stop_run(client, agent_id, run))
        except Exception:  # noqa: BLE001
            self.log.debug("Could not clean up a half-started agent", exc_info=True)
