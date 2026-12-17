"""ClaudeCloudFactory's runtime: Managed Agents sessions, paid by API tokens.

The three verbs of ``samdesk_contracts.factory.AgentFactory`` answered with the
``anthropic`` SDK (``client.beta.sessions`` and friends, which set the
``managed-agents-2026-04-01`` beta header themselves):

* ``launch`` creates one session with ``initial_events`` holding the work
  order, so the work starts in the same call. The session id is the run key.
* ``poll`` reads the session. A session has a ``status`` but no stop reason:
  that is on its ``session.status_idle`` event, so an idle session costs one
  ``events.list`` (newest idle event). Done is *idle with ``end_turn`` and a
  pull request on the order's branch*; nothing before that.
* ``cancel`` sends ``user.interrupt`` to a session that is running and
  confirms it went idle. A session that is already idle or terminated gets no
  event at all: once an order is settled nothing more is sent.

Nothing here archives or deletes an agent, an environment or a session.

One blind relaunch would open a second pull request, so a create whose outcome
is unknown (timeout, connection error, 5xx) never retries. ``launch`` looks the
session up by the order id it put in the session metadata and adopts it, and
when even that lookup fails it raises a plain ``RuntimeError`` so the manager
leaves its ``CLOUDLAUNCHING`` mark and never launches the order again. Only a
429 or 529, which Anthropic returns before doing any work, is retryable.
"""

from __future__ import annotations

import base64
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping, Optional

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
    resolve_github_token,
    resolve_issue_pictures,
)
from samdesk_contracts.trace import TraceFile
from samdesk_contracts.wire import claude_cloud as wire
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.factory import (
    DEFAULT_ANTHROPIC_MODEL,
    ModelProviderError,
    model_for_provider,
    split_provider,
)

from ClaudeCloudManager.events import SessionFollower, suffix

log = logging.getLogger("ClaudeCloudFactory.runtime")

# Heads the factories clone from. A ref outside this list is a fix on a branch
# that already has a pull request (the same rule ``CloudFactoryManager`` uses).
BASE_BRANCH_CANDIDATES = ("dev", "agents", "master", "main")
# One API call that is not a stream may take this long.
CALL_TIMEOUT_SEC = 60.0
# ``cancel`` confirms the interrupt landed: this many looks, this far apart.
CANCEL_VERIFY_CHECKS = 5
CANCEL_VERIFY_SEC = 1.0
# How far back a lookup for an unconfirmed create goes.
LOOKUP_WINDOW_SEC = 300
MOUNT_ROOT = "/workspace"
# What a model with no setting of its own is run as.
DEFAULT_MODEL = DEFAULT_ANTHROPIC_MODEL
# ``cloud_order_from_work`` fills an order that named no model with Cursor's ``auto``.
DEFAULT_ORDER_MODEL = "auto"

_CREDIT = re.compile(r"credit balance is too low|insufficient.{0,20}credit", re.IGNORECASE)


class LaunchOutcomeUnknown(RuntimeError):
    """A session may exist for this order and could not be found.

    Deliberately not an ``AgentError``: the manager treats any other exception
    as "outcome not known" and keeps its launch mark, which is what stops the
    order from being launched (and a pull request opened) a second time.
    """


def is_fix_order(order: Mapping[str, Any]) -> bool:
    """A fix pushes to a branch that already has a pull request; it opens none."""
    if str(order.get(work_wire.FIXES_PR_FIELD) or "").strip().lstrip("#"):
        return True
    ref = str(order.get("ref") or "").strip()
    return bool(ref) and ref not in BASE_BRANCH_CANDIDATES


def branch_for(order: Mapping[str, Any]) -> str:
    """``samdesk/issue-<n>-<short id>`` for a new order; the ref itself for a fix."""
    short = re.sub(r"[^0-9a-zA-Z]", "", str(order.get("order_id") or ""))[:8] or "order"
    issue = str(order.get("issue") or "").strip().lstrip("#")
    if issue.isdigit():
        return f"samdesk/issue-{issue}-{short}"
    return f"samdesk/order-{short}"


def budget_param(raw: Any) -> Optional[dict[str, Any]]:
    """``BUDGET_USD`` (dollars, blank = none) as the session ``budget`` argument."""
    text = str(raw if raw is not None else "").strip().lstrip("$")
    if not text:
        return None
    try:
        dollars = float(text)
    except ValueError:
        dollars = -1.0
    cents = int(round(dollars * 100)) if dollars > 0 else 0
    if cents <= 0:
        raise AgentStartupError(
            f"BUDGET_USD {raw!r} is not a positive dollar amount (empty means no cap)"
        )
    return {"type": "limit", "max_list_cost": {"amount": str(cents), "currency": "USD"}}


def work_order_text(
    order: Mapping[str, Any],
    *,
    owner: str,
    repo: str,
    base: str,
    branch: str,
    fixing: bool,
    pr_number: str = "",
) -> str:
    """The one ``user.message``: the order, then the branch and PR instructions."""
    title = str(order["title"]).strip()
    issue = str(order.get("issue") or "").strip().lstrip("#")
    head = [str(order["instructions"]).strip(), ""]
    if fixing:
        target = f" (pull request #{pr_number})" if pr_number else ""
        steps = [
            f"This is a fix to the existing branch `{branch}`{target} of {owner}/{repo}. "
            "That branch is already checked out.",
            f"1. Make the fix, commit it with a message titled: {title}",
            f"2. Run `git push origin {branch}`. Push to this branch only.",
            "3. Do not create a branch and do not open a pull request: one already exists.",
            "4. Stop once the push is done.",
        ]
    else:
        closes = (
            f" Its description must contain the line `Closes #{issue}`." if issue.isdigit() else ""
        )
        steps = [
            f"The repository {owner}/{repo} is checked out on `{base}`.",
            f"1. Create the branch `{branch}` from `{base}` and switch to it.",
            f"2. Make the change and commit it with a message titled: {title}",
            f"3. Run `git push -u origin {branch}`.",
            f"4. Open a pull request into `{base}` with the `create_pull_request` tool "
            f"(owner `{owner}`, repo `{repo}`, head `{branch}`, base `{base}`, "
            f"title `{title}`).{closes}",
            "5. Open exactly one pull request. Do not merge it. Stop once it is open.",
        ]
    tail = [
        "",
        "Keep this change small and self-contained. Touch only what the task needs, "
        "do not reformat unrelated code, and do not add dependencies.",
    ]
    return "\n".join(head + steps + tail)


def picture_blocks(pictures: list[Any]) -> list[dict[str, Any]]:
    """``image`` content blocks for ``IssuePicture`` objects or URLs."""
    blocks: list[dict[str, Any]] = []
    for item in pictures:
        if isinstance(item, str):
            url, data, mime = item.strip(), b"", ""
        else:
            url = str(getattr(item, "url", "") or "").strip()
            data = getattr(item, "data", b"") or b""
            mime = str(getattr(item, "mime_type", "") or "").strip()
        if data:
            blocks.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": mime or "image/png",
                        "data": base64.b64encode(data).decode("ascii"),
                    },
                }
            )
        elif url:
            blocks.append({"type": "image", "source": {"type": "url", "url": url}})
    return blocks


class ClaudeCloudFactory:
    """Launch, follow and stop Managed Agents sessions."""

    log_name = "ClaudeCloudFactory.runtime"

    def __init__(
        self,
        *,
        client: Any = None,
        api_key: Optional[str] = None,
        config: Optional[Callable[[], Mapping[str, str]]] = None,
        github: Optional[Callable[..., Any]] = None,
        resolve_ref: Optional[Callable[[str, str], str]] = None,
        resolve_pictures: Optional[Callable[..., Any]] = None,
        trace_factory: Optional[Callable[..., Any]] = None,
        github_token: Optional[Callable[[], str]] = None,
        budget_usd: Any = "",
        model: str = DEFAULT_MODEL,
        on_account_error: Optional[Callable[[str, str], None]] = None,
        sleep: Callable[[float], None] = time.sleep,
        follow_traces: bool = True,
    ) -> None:
        self.log = logging.getLogger(self.log_name)
        self._client = client
        self._api_key = api_key
        self._config = config or (lambda: {})
        self.github = github or github_request
        self._resolve_ref = resolve_ref
        self._resolve_pictures = resolve_pictures or resolve_issue_pictures
        self._trace_factory = trace_factory or TraceFile.open
        self._github_token = github_token or resolve_github_token
        self.budget_usd = budget_usd
        self.model = (model or DEFAULT_MODEL).strip() or DEFAULT_MODEL
        self._on_account_error = on_account_error
        self._sleep = sleep
        self.follow_traces = follow_traces
        self._on_agent: Optional[Callable[[str, str], None]] = None
        self._run_open: Optional[Callable[[str], bool]] = None
        self._followers: dict[str, SessionFollower] = {}
        self._follow_lock = threading.Lock()
        self.cancel_verify_sec = CANCEL_VERIFY_SEC
        self.linger_sec = 60.0
        self.stream_retry_sec = 3.0

    # --- client ---

    def client(self) -> Any:
        """The SDK client, made on first use so importing this module needs no key."""
        if self._client is None:
            key = self._api_key if self._api_key is not None else get_secret("ANTHROPIC_API_KEY")
            if not str(key or "").strip():
                raise AgentStartupError("ANTHROPIC_API_KEY is not set")
            import anthropic

            self._client = anthropic.Anthropic(api_key=key, timeout=CALL_TIMEOUT_SEC)
        return self._client

    def _no_retry(self) -> Any:
        """The client for a call that must not be repeated by the SDK."""
        client = self.client()
        with_options = getattr(client, "with_options", None)
        return with_options(max_retries=0) if callable(with_options) else client

    # --- hooks the manager binds ---

    def bind_on_agent(self, callback: Optional[Callable[[str, str], None]]) -> None:
        self._on_agent = callback

    def bind_run_open(self, predicate: Callable[[str], bool]) -> None:
        self._run_open = predicate

    def transcript_open(self, session_id: str) -> bool:
        predicate = self._run_open
        return True if predicate is None else bool(predicate(session_id))

    def _notify_agent(self, session_id: str, run_id: str) -> None:
        callback = self._on_agent
        if callback is not None:
            callback(session_id, run_id)

    # --- launching ---

    def launch(self, order: Mapping[str, Any]) -> RunHandle:
        """Start a session for one parsed WORK order. Never calls ``agents.create``."""
        config = wire.parse_claudecloud_config(self._config())
        missing = wire.missing_config(config)
        if missing:
            raise AgentStartupError(
                "ClaudeCloudFactory is not set up (missing "
                + ", ".join(missing)
                + "). Run `python -m ClaudeCloudManager setup` once."
            )
        chosen = str(order.get("who") or order.get("model") or "").strip()
        if chosen.lower() == DEFAULT_ORDER_MODEL:
            chosen = ""  # what an order with no MODEL cable carries: no preference
        try:
            model = model_for_provider(chosen, "anthropic") if chosen else ""
        except ModelProviderError as exc:
            raise AgentStartupError(str(exc)) from exc
        model = model or split_provider(self.model)[1]

        token = str(self._github_token() or "").strip()
        if not token:
            raise AgentStartupError("GH_TOKEN is not set: the session cannot clone the repository")
        repo_url = str(order["repo_url"])
        parsed = parse_github_repo(repo_url)
        if not parsed and "://" not in repo_url and not repo_url.startswith("git@"):
            parsed = parse_github_repo(f"https://github.com/{repo_url.strip('/')}")
        if not parsed:
            raise AgentStartupError(f"{repo_url!r} is not a GitHub repository")
        owner, repo = parsed
        url = f"https://github.com/{owner}/{repo}"

        fixing = is_fix_order(order)
        pr_number = str(order.get(work_wire.FIXES_PR_FIELD) or "").strip().lstrip("#")
        ref = str(order.get("ref") or "").strip()
        if fixing and not ref:
            ref = self._pull_head(owner, repo, pr_number)
        base = ref if fixing else self._base_branch(url, ref)
        branch = ref if fixing else branch_for(order)
        budget = budget_param(order.get("budget_usd") or self.budget_usd)

        pictures = list(order.get("pictures") or ())
        if pictures:
            pictures, dropped = self._resolve_pictures(
                pictures, repo_url=url, issue=str(order.get("issue") or "")
            )
            for item in dropped:
                self.log.warning("Omitting picture the session cannot fetch: %s", item)
        text = work_order_text(
            order,
            owner=owner,
            repo=repo,
            base=base,
            branch=branch,
            fixing=fixing,
            pr_number=pr_number,
        )
        content: list[dict[str, Any]] = [{"type": "text", "text": text}]
        if pictures:
            content[0]["text"] += "\n\nReference images are attached. Use them as visual context."
            content += picture_blocks(pictures)

        metadata = {
            "order_id": str(order.get("order_id") or ""),
            "issue": str(order.get("issue") or "").strip().lstrip("#"),
            "graph": str(order.get("graph") or ""),
            "branch": branch,
            "repo": f"{owner}/{repo}",
            "kind": "fix" if fixing else "order",
            "fixes_pr": pr_number,
        }
        metadata = {key: value[:500] for key, value in metadata.items() if value}
        kwargs: dict[str, Any] = {
            "agent": {
                "type": "agent_with_overrides",
                "id": config["agent_id"],
                "version": int(config["agent_version"]),
                "model": model,
            },
            "environment_id": config["environment_id"],
            "title": str(order["title"]).strip()[:200],
            "metadata": metadata,
            "resources": [
                {
                    "type": "github_repository",
                    "url": url,
                    "authorization_token": token,
                    "checkout": {"type": "branch", "name": base},
                }
            ],
            "initial_events": [{"type": "user.message", "content": content}],
        }
        if budget is not None:
            kwargs["budget"] = budget
        if config.get("vault_id"):
            kwargs["vault_ids"] = [config["vault_id"]]

        self.log.info(
            "Launching Managed Agents session model=%s repo=%s/%s base=%s branch=%s%s",
            model,
            owner,
            repo,
            base,
            branch,
            " (fix)" if fixing else "",
        )
        started = time.time()
        try:
            session = self._no_retry().beta.sessions.create(**kwargs)
        except AgentError:
            raise
        except Exception as exc:  # noqa: BLE001
            session = self._after_create_failure(exc, order, config, started, token)
        session_id = str(getattr(session, "id", "") or "")
        if not session_id:
            session = self._after_create_failure(
                RuntimeError("sessions.create returned no id"), order, config, started, token
            )
            session_id = str(getattr(session, "id", "") or "")
        self._notify_agent(session_id, session_id)
        self.log.info("Session %s running", session_id)

        header = {
            "graph": str(order.get("graph") or ""),
            "issue": str(order.get("issue") or "").strip().lstrip("#"),
        }
        trace = self._open_trace(session_id, **header)
        if trace is not None:
            trace.write(
                "run",
                run_id=session_id,
                prompt=text,
                pictures=len(pictures),
                order_id=str(order.get("order_id") or ""),
                repo_url=url,
                title=str(order["title"]),
                model=model,
                branch=branch,
                kind=metadata.get("kind", "order"),
            )
        self._start_follower(session_id, trace)
        return RunHandle(run_key=session_id, run_id=session_id)

    def _base_branch(self, url: str, ref: str) -> str:
        if self._resolve_ref is not None:
            return self._resolve_ref(url, ref)
        from CloudFactoryManager.runtime import resolve_starting_ref

        return resolve_starting_ref(url, ref, logger=self.log)

    def _pull_head(self, owner: str, repo: str, number: str) -> str:
        """Head branch of the pull a fix order names, when the order gave no ref."""
        if not number.isdigit():
            raise AgentStartupError("a fix order names neither a branch nor a pull request")
        ok, payload, err = self.github("GET", f"/repos/{owner}/{repo}/pulls/{number}")
        head = (payload or {}).get("head") if ok and isinstance(payload, dict) else None
        ref = str((head or {}).get("ref") or "").strip()
        if not ref:
            raise AgentStartupError(
                f"could not read the branch of {owner}/{repo} pull #{number}: {err or 'no head'}"
            )
        return ref

    # --- create failures ---

    def _after_create_failure(
        self,
        exc: Exception,
        order: Mapping[str, Any],
        config: Mapping[str, str],
        started: float,
        token: str,
    ) -> Any:
        """Sort a failed ``sessions.create``: refused (startup error) or unknown.

        Refused before any work started: 4xx, and the two codes Anthropic sends
        before doing anything (429, 529). Anything else (timeout, connection
        reset, 5xx) may have created the session, so it is looked up by the
        order id in its metadata and adopted; if that cannot be done the order
        is never launched again.
        """
        code = int(getattr(exc, "status_code", 0) or 0)
        message = self._describe(exc, token)
        if _CREDIT.search(message):
            self._account_error("credit", "Anthropic credit balance is too low: add credit in the Console")
            raise AgentStartupError(
                "Anthropic credit balance is too low: add credit in the Console, then abort and resend the order"
            ) from exc
        if code in (401, 403):
            self._account_error("auth", f"Anthropic rejected ANTHROPIC_API_KEY ({code}): {message}")
            raise AgentStartupError(
                f"Anthropic rejected ANTHROPIC_API_KEY ({code}): {message}"
            ) from exc
        if code in (429, 529):
            raise AgentStartupError(
                f"Anthropic is busy ({code}): {message}",
                retryable=True,
                retry_after=self._retry_after(exc),
            ) from exc
        if 400 <= code < 500:
            raise AgentStartupError(
                f"session could not be created ({code}): {message}"
            ) from exc
        found = self._find_session(order, config, started)
        if found is not None:
            self.log.warning(
                "sessions.create failed (%s) but session %s exists for order %s; adopting it",
                message,
                getattr(found, "id", "?"),
                order.get("order_id"),
            )
            return found
        raise LaunchOutcomeUnknown(
            f"sessions.create failed ({message}) and no session for order "
            f"{order.get('order_id')} could be found; not launching again"
        ) from exc

    def _find_session(
        self, order: Mapping[str, Any], config: Mapping[str, str], started: float
    ) -> Optional[Any]:
        """The session this order created, by its metadata. Raises when the lookup fails."""
        wanted = str(order.get("order_id") or "")
        since = datetime.fromtimestamp(
            started - 30, tz=timezone.utc
        ) - timedelta(seconds=LOOKUP_WINDOW_SEC)
        try:
            page = self.client().beta.sessions.list(
                agent_id=config["agent_id"],
                created_at_gte=since.isoformat(),
                order="desc",
                limit=100,
            )
            for item in page:
                if str((getattr(item, "metadata", None) or {}).get("order_id") or "") == wanted:
                    return item
        except Exception as exc:  # noqa: BLE001
            raise LaunchOutcomeUnknown(
                f"could not look up a session for order {wanted}: {self._describe(exc)}"
            ) from exc
        return None

    @staticmethod
    def _retry_after(exc: BaseException) -> Optional[float]:
        response = getattr(exc, "response", None)
        try:
            raw = response.headers.get("retry-after") if response is not None else None
            return float(raw) if raw else None
        except (TypeError, ValueError, AttributeError):
            return None

    @staticmethod
    def _describe(exc: BaseException, token: str = "") -> str:
        text = str(getattr(exc, "message", "") or exc)
        return text.replace(token, "***") if token else text

    def _account_error(self, kind: str, message: str) -> None:
        sink = self._on_account_error
        if sink is not None:
            try:
                sink(kind, message)
            except Exception:  # noqa: BLE001
                self.log.debug("Could not record the account error", exc_info=True)

    # --- polling ---

    def poll(self, run_key: str) -> RunStatus:
        """Where the session is. Done = idle with ``end_turn`` and a pull request."""
        try:
            session = self.client().beta.sessions.retrieve(run_key)
        except AgentError:
            raise
        except Exception as exc:  # noqa: BLE001
            if int(getattr(exc, "status_code", 0) or 0) == 404:
                return RunStatus(wire.STATUS_ERROR, detail=f"session {run_key} no longer exists")
            raise AgentRunError(f"could not read session {run_key}: {self._describe(exc)}") from exc

        status = str(getattr(session, "status", "") or "")
        meta = dict(getattr(session, "metadata", None) or {})
        if status == "terminated":
            return RunStatus(wire.STATUS_ERROR, detail=self._terminated_detail(run_key))
        if status != "idle":
            return RunStatus(wire.STATUS_RUNNING)

        stop, event = self._latest_idle(run_key)
        if stop is None:
            # Idle with no idle event yet: the event is still on its way.
            return RunStatus(wire.STATUS_RUNNING)
        if stop == "end_turn":
            return self._finished_turn(meta)
        if stop == "budget_reached":
            return RunStatus(wire.STATUS_ERROR, detail="budget reached")
        if stop == "requires_action":
            self._interrupt_quietly(run_key)
            return RunStatus(
                wire.STATUS_ERROR,
                detail="session is waiting for a tool confirmation (requires_action); "
                "the toolset should be always_allow. Interrupted.",
            )
        if stop == "retries_exhausted":
            return RunStatus(wire.STATUS_ERROR, detail="session gave up after retries (retries_exhausted)")
        if stop == "refusal":
            details = getattr(event, "stop_details", None)
            why = str(getattr(details, "category", "") or "")
            return RunStatus(wire.STATUS_ERROR, detail=f"model refused the work{f' ({why})' if why else ''}")
        return RunStatus(wire.STATUS_ERROR, detail=f"session stopped: {stop or 'unknown'}")

    def _latest_idle(self, session_id: str) -> tuple[Optional[str], Any]:
        try:
            page = self.client().beta.sessions.events.list(
                session_id, types=["session.status_idle"], order="desc", limit=1
            )
            for event in page:
                reason = getattr(event, "stop_reason", None)
                return str(getattr(reason, "type", "") or ""), event
        except Exception as exc:  # noqa: BLE001
            raise AgentRunError(
                f"could not read events of session {session_id}: {self._describe(exc)}"
            ) from exc
        return None, None

    def _terminated_detail(self, session_id: str) -> str:
        detail = "session terminated"
        try:
            page = self.client().beta.sessions.events.list(
                session_id, types=["session.error"], order="desc", limit=1
            )
            for event in page:
                error = getattr(event, "error", None)
                message = str(
                    getattr(error, "message", "")
                    or (error.get("message") if isinstance(error, dict) else "")
                    or ""
                )
                if message:
                    detail = f"session terminated: {message}"
                    if _CREDIT.search(message):
                        self._account_error("credit", message)
                break
        except Exception:  # noqa: BLE001 - the detail is a nicety
            self.log.debug("Could not read the error of %s", session_id, exc_info=True)
        return detail

    def _finished_turn(self, meta: Mapping[str, str]) -> RunStatus:
        """The agent stopped. Look for its pull request on GitHub."""
        branch = str(meta.get("branch") or "").strip()
        repo = str(meta.get("repo") or "").strip()
        fixing = str(meta.get("kind") or "") == "fix"
        pr_number = str(meta.get("fixes_pr") or "").strip()
        if repo.count("/") != 1 or not branch:
            return RunStatus(
                wire.STATUS_ERROR, detail="session has no branch or repo metadata to find its pull request"
            )
        owner, name = repo.split("/", 1)
        if fixing and pr_number.isdigit():
            url = f"https://github.com/{owner}/{name}/pull/{pr_number}"
        else:
            url = self._find_pull(owner, name, branch)
        if url:
            return RunStatus(
                wire.STATUS_RUNNING, result=url, detail="end_turn", provider_finished=True
            )
        if fixing:
            return RunStatus(
                wire.STATUS_RUNNING, detail="fix pushed", provider_finished=True
            )
        return RunStatus(
            wire.STATUS_ERROR,
            detail=f"agent finished (end_turn) but no pull request exists on branch {branch}",
        )

    def _find_pull(self, owner: str, repo: str, branch: str) -> str:
        """Pull request URL with ``branch`` as its head, preferring an open one."""
        ok, payload, err = self.github(
            "GET",
            f"/repos/{owner}/{repo}/pulls",
            query={"head": f"{owner}:{branch}", "state": "all", "per_page": 20},
        )
        if not ok or not isinstance(payload, list):
            # A failed lookup is not "no pull request": say so and ask again next poll.
            raise AgentRunError(f"could not look up pull requests on {owner}/{repo}: {err or 'bad reply'}")
        pulls = [item for item in payload if isinstance(item, dict) and item.get("html_url")]
        pulls.sort(key=lambda item: item.get("state") != "open")
        return str(pulls[0]["html_url"]) if pulls else ""

    # --- cancelling ---

    def cancel(self, run_key: str) -> list[str]:
        """Interrupt a running session and confirm it is idle. Returns ids it stopped.

        A session that is idle or terminated is already stopped: nothing is
        sent. Raises ``AgentRunError`` when it is still running after the
        interrupt, so the manager keeps the order and tries again.
        """
        client = self.client()
        try:
            session = client.beta.sessions.retrieve(run_key)
        except Exception as exc:  # noqa: BLE001
            if int(getattr(exc, "status_code", 0) or 0) == 404:
                return []
            raise AgentRunError(f"could not read session {run_key}: {self._describe(exc)}") from exc
        if str(getattr(session, "status", "") or "") in ("idle", "terminated"):
            return []
        try:
            client.beta.sessions.events.send(run_key, events=[{"type": "user.interrupt"}])
        except Exception as exc:  # noqa: BLE001
            raise AgentRunError(f"could not interrupt session {run_key}: {self._describe(exc)}") from exc
        for attempt in range(CANCEL_VERIFY_CHECKS):
            if attempt:
                self._sleep(self.cancel_verify_sec)
            try:
                state = str(getattr(client.beta.sessions.retrieve(run_key), "status", "") or "")
            except Exception as exc:  # noqa: BLE001
                raise AgentRunError(
                    f"could not confirm session {run_key} stopped: {self._describe(exc)}"
                ) from exc
            if state in ("idle", "terminated"):
                self.log.info("Session %s interrupted", suffix(run_key))
                return [run_key]
        raise AgentRunError(f"session {run_key} is still running after user.interrupt")

    def _interrupt_quietly(self, session_id: str) -> None:
        try:
            self.client().beta.sessions.events.send(session_id, events=[{"type": "user.interrupt"}])
        except Exception:  # noqa: BLE001 - the order is failed either way
            self.log.warning("Could not interrupt session %s", session_id, exc_info=True)

    # --- traces ---

    def _open_trace(self, session_id: str, **header: str) -> Any:
        try:
            return self._trace_factory(session_id, **header)
        except Exception:  # noqa: BLE001 - a trace must never fail a launch
            self.log.warning("Could not open the trace of %s", session_id, exc_info=True)
            return None

    def _start_follower(self, session_id: str, trace: Any) -> None:
        if not self.follow_traces:
            return
        with self._follow_lock:
            for sid in [s for s, f in self._followers.items() if not f.alive]:
                del self._followers[sid]
            follower = self._followers.get(session_id)
            if follower is not None and follower.alive:
                return
            follower = SessionFollower(
                self.client,
                session_id,
                trace=trace,
                log=self.log,
                run_open=self.transcript_open,
                linger_sec=self.linger_sec,
                retry_sec=self.stream_retry_sec,
            )
            self._followers[session_id] = follower
        follower.start()

    def follow(self, session_id: str, run_id: str = "") -> None:
        """Reattach the trace of a session that outlived this process."""
        with self._follow_lock:
            known = self._followers.get(session_id)
            if known is not None and known.alive:
                return
        trace = self._open_trace(session_id)
        if trace is not None:
            trace.write("reattach", run_id=run_id or session_id)
        self._start_follower(session_id, trace)

    def close(self) -> None:
        """Stop the follow threads. Sessions are left exactly as they are."""
        with self._follow_lock:
            followers = list(self._followers.values())
            self._followers.clear()
        for follower in followers:
            follower.stop()
        for follower in followers:
            follower.join(2.0)
