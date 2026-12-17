"""GH Access model: the repo URL, the branch, and the GitHub poll, with no display.

A graph runner hosts it headless; until the canvas is a viewer the canvas
hosts the same class (``samdesk_ui.hosted_model``) and ``gh_access_app`` is its
view. ``source/contracts/redis/runner.md`` ("Node model") is the contract.

The model holds one GitHub repo URL and the branch chosen for it, writes them
on the ``repo`` and ``target`` outputs, and polls GitHub for the connection
lamp and the branch list. One check is a worker job (``ctx.port.submit``): the
repo check, then, when the repo answers, the branch list, each conditional on
its ETag. The next check is a timer (``ctx.port.call_later``) whose delay comes
from the budget fields of the last answer (``poll_wait_sec``): short when the
next call is conditional, long after a failure or a low budget, until the
rate-limit reset after a rate limit.

``GIT_URL`` and ``BRANCH`` are graph parameters, kept in step with what is
shown so Capture saves them. The view's URL field sends the public
``set_gh_url`` and its dropdown the ``set_branch`` input.
"""

from __future__ import annotations

import time
from typing import Any, Mapping, Optional

from samdesk_contracts import clear_fe_error, load_parameter_names, log_fe_error
from samdesk_contracts.actions import ActionParam, NodeAction
from samdesk_contracts.human_gate import check_repo, list_branches, parse_github_repo
from samdesk_contracts.runner.model import Cancel, ModelContext, NodeModel

from gh_access_actions import ACTIONS, PINS

NODE = "GhAccessNode"
PARAM_GIT_URL = "GIT_URL"
PARAM_BRANCH = "BRANCH"

# Steady cadence after the first check has an ETag. A 304 does not spend the
# shared GitHub budget, so this stays short. Counted failures wait longer.
POLL_INTERVAL_SEC = 3.0
POLL_BACKOFF_SEC = 60.0
POLL_MAX_BACKOFF_SEC = 3600.0
# Below this, a check that cannot be conditional yields the token to the
# gates and the factories instead of polling every few seconds.
RATE_LIMIT_SLOW_BELOW = 100

IDLE = "idle"
CHECKING = "checking"
REACHABLE = "reachable"
UNREACHABLE = "unreachable"


def poll_wait_sec(
    *,
    remaining: Optional[float] = None,
    rate_limited: bool = False,
    reset_at: Optional[float] = None,
    retry_after: Optional[float] = None,
    failed: bool = False,
    has_etag: bool = False,
    now: Optional[float] = None,
) -> float:
    """Seconds until the next repo check.

    A conditional check stays on ``POLL_INTERVAL_SEC``. A counted failure, or
    a low ``X-RateLimit-Remaining`` when the next call cannot send
    ``If-None-Match``, waits ``POLL_BACKOFF_SEC``. A rate-limited response
    waits until ``X-RateLimit-Reset`` (or ``Retry-After``), and never longer
    than one hour.
    """
    if rate_limited:
        clock = time.time() if now is None else now
        reset = _as_float(reset_at)
        if reset is not None:
            wait = reset - clock
            if wait > 0:
                return _clamp_wait(wait)
        delay = _as_float(retry_after)
        if delay is not None and delay > 0:
            return _clamp_wait(delay)
        return POLL_BACKOFF_SEC
    if failed:
        return POLL_BACKOFF_SEC
    left = _as_float(remaining)
    if left is not None and left < RATE_LIMIT_SLOW_BELOW and not has_etag:
        return POLL_BACKOFF_SEC
    return POLL_INTERVAL_SEC


def _clamp_wait(seconds: float) -> float:
    if seconds < POLL_INTERVAL_SEC:
        return POLL_INTERVAL_SEC
    if seconds > POLL_MAX_BACKOFF_SEC:
        return POLL_MAX_BACKOFF_SEC
    return seconds


def _budget_wait(
    result: object, *, failed: bool, rate_limited: bool, has_etag: bool
) -> float:
    """Seconds until the next call, from one GitHub result's budget fields."""
    return poll_wait_sec(
        remaining=getattr(result, "remaining", None),
        rate_limited=rate_limited,
        reset_at=getattr(result, "reset_at", None),
        retry_after=getattr(result, "retry_after", None),
        failed=failed,
        has_etag=has_etag,
    )


def _branch_view(result: object) -> tuple[bool, bool, bool, object, str]:
    """``(ok, rate_limited, not_modified, names, error)`` for ``list_branches``."""
    seq = result if isinstance(result, tuple) else ()
    ok = bool(seq[0]) if seq else False
    names = seq[1] if len(seq) > 1 else None
    err = str(seq[2]) if len(seq) > 2 and seq[2] else ""
    rate_limited = bool(getattr(result, "rate_limited", False)) or (
        "rate limit" in err.lower()
    )
    return ok, rate_limited, bool(getattr(result, "not_modified", False)), names, err


def _repo_view(result: object) -> tuple[bool, bool, str]:
    """``(ok, rate_limited, error)`` for a ``check_repo`` result."""
    pair = result if isinstance(result, tuple) else ()
    ok = bool(pair[0]) if pair else False
    err = str(pair[1]) if len(pair) > 1 and pair[1] else ""
    rate_limited = bool(getattr(result, "rate_limited", False)) or (
        "rate limit" in err.lower()
    )
    return ok, rate_limited, err


def _as_float(value: object) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


INPUTS: tuple[NodeAction, ...] = (
    NodeAction(
        name="set_branch",
        fn="gh_access_model.set_branch",
        summary="Choose the branch broadcast on the target pin (the dropdown).",
        params=(ActionParam("branch", "str", "A branch name; blank clears the choice."),),
        returns="nothing",
    ),
)


def _fetch(owner: str, repo: str, etag: str, branch_etag: str) -> tuple[object, object]:
    """One poll, on a worker: the repo check, then the branch list when the repo answers."""
    result = check_repo(owner, repo, if_none_match=etag)
    branch_result = None
    ok, rate_limited, _err = _repo_view(result)
    if (ok or bool(getattr(result, "not_modified", False))) and not rate_limited:
        branch_result = list_branches(owner, repo, if_none_match=branch_etag)
    return result, branch_result


class GhAccessModel(NodeModel):
    """Holds a repo URL and a branch, and keeps the repo's lamp and branch list."""

    node_name = NODE
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS
    inputs = INPUTS

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self._url = self._parameters.get(PARAM_GIT_URL, "").strip()
        self._branch = self._parameters.get(PARAM_BRANCH, "").strip()
        self._branches: list[str] = []
        self._status = CHECKING if self._url else IDLE
        self._error = ""
        self._etag = ""
        self._etag_url = ""
        self._branch_etag = ""
        self._branch_etag_url = ""
        self._started = False
        self._timer: Optional[Cancel] = None
        self._inflight = False
        self._recheck = False
        self._sync_parameters()

    # --- state ------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        return {
            "url": self._url,
            "branch": self._branch,
            "branches": list(self._branches),
            "status": self._status,
            "error": self._error,
        }

    def restore(self, state: Mapping[str, Any]) -> None:
        """Take back the branch list for the same URL; the status is checked afresh."""
        names = state.get("branches")
        if str(state.get("url") or "").strip() == self._url and isinstance(names, list):
            self._branches = [str(name) for name in names if str(name).strip()]

    # --- lifecycle --------------------------------------------------------

    def start(self) -> None:
        self._started = True
        self._publish()
        self._schedule(0.0)

    def stop(self) -> None:
        self._started = False
        self._cancel()

    def on_parameters(self, changed: Mapping[str, str]) -> None:
        if PARAM_GIT_URL in changed:
            self.set_gh_url(changed[PARAM_GIT_URL])
        if PARAM_BRANCH in changed:
            self.set_branch(changed[PARAM_BRANCH])

    # --- actions and inputs -----------------------------------------------

    def set_gh_url(self, url: str) -> None:
        """set_gh_url. Broadcast this GitHub URL on the repo pin. Blank clears it."""
        text = str(url or "").strip()
        changed = text != self._url
        self._url = text
        self._etag = ""
        self._etag_url = ""
        self._branch_etag = ""
        self._branch_etag_url = ""
        if changed:
            self._branch = ""
            self._branches = []
        self._error = ""
        # Pending until the check returns. An empty field is red, and still idle.
        self._status = CHECKING if text else IDLE
        if not text:
            clear_fe_error(NODE, instance=self.ctx.member_id)
        self._sync_parameters()
        self._publish()
        self.changed()
        if self._started and text:
            self._check_soon()
        elif not text:
            self._cancel()

    def get_remote_status(self) -> str:
        """get_remote_status. The connection lamp: idle, checking, reachable, unreachable.

        A rate limit is unreachable. The canvas log names it.
        """
        return self._status

    def set_branch(self, branch: str) -> None:
        """View input: the branch dropdown. Broadcast it on the target pin."""
        self._branch = str(branch or "").strip()
        self._sync_parameters()
        self._publish()
        self.changed()

    # --- the poll -----------------------------------------------------------

    def _cancel(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _schedule(self, delay: float) -> None:
        self._cancel()
        if self._started and self._url:
            self._timer = self.ctx.port.call_later(max(0.0, delay), self._check)

    def _check_soon(self) -> None:
        """A new URL (or the same one entered again): check now, after any read in flight."""
        if self._inflight:
            self._recheck = True
        else:
            self._schedule(0.0)

    def _check(self) -> None:
        self._timer = None
        if not self._started or not self._url:
            return
        if self._inflight:
            self._recheck = True
            return
        url = self._url
        parsed = parse_github_repo(url)
        if not parsed:
            log_fe_error(NODE, "Unsupported GitHub URL", instance=self.ctx.member_id)
            self._status = UNREACHABLE
            self._error = "Unsupported GitHub URL"
            self.changed()
            self._schedule(POLL_INTERVAL_SEC)
            return
        owner, repo = parsed
        etag = self._etag if self._etag_url == url else ""
        branch_etag = self._branch_etag if self._branch_etag_url == url else ""
        self._inflight = True
        self.ctx.port.submit(
            lambda: _fetch(owner, repo, etag, branch_etag),
            on_done=lambda answer: self._checked(url, answer),
            on_error=lambda exc: self._check_failed(url, exc),
        )

    def _after_read(self, url: str) -> bool:
        """Close the read in flight. False when its answer is stale (the URL changed)."""
        self._inflight = False
        again, self._recheck = self._recheck, False
        if not self._started:
            return False
        if url != self._url:
            self._schedule(0.0)
            return False
        if again:
            self._schedule(0.0)
        return True

    def _check_failed(self, url: str, exc: BaseException) -> None:
        if not self._after_read(url):
            return
        message = str(exc) or type(exc).__name__
        log_fe_error(NODE, message, exc, instance=self.ctx.member_id)
        self._status = UNREACHABLE
        self._error = message
        self._etag = ""
        self._etag_url = ""
        self.changed()
        if self._timer is None:
            self._schedule(POLL_BACKOFF_SEC)

    def _checked(self, url: str, answer: tuple[object, object]) -> None:
        pending = self._recheck
        if not self._after_read(url):
            return
        result, branch_result = answer
        ok, rate_limited, err = _repo_view(result)
        not_modified = bool(getattr(result, "not_modified", False))
        member = self.ctx.member_id
        if not_modified or ok:
            clear_fe_error(NODE, instance=member)
            status, message = REACHABLE, ""
        elif rate_limited:
            message = "Rate limit exceeded"
            log_fe_error(NODE, message, instance=member)
            status = UNREACHABLE
        else:
            message = err or "Connection failed"
            log_fe_error(NODE, message, instance=member)
            status = UNREACHABLE
        names: Optional[list[str]] = None
        branch_failed = False
        branch_rate = False
        if branch_result is not None:
            b_ok, branch_rate, b_fresh, b_names, b_err = _branch_view(branch_result)
            if branch_rate:
                status, message = UNREACHABLE, "Rate limit exceeded"
                log_fe_error(NODE, message, instance=member)
            elif not b_ok:
                branch_failed = True
                status, message = UNREACHABLE, b_err or "Failed to list branches"
                log_fe_error(NODE, message, instance=member)
            elif b_fresh or b_names is None:
                names = None
            elif isinstance(b_names, list):
                names = [str(name) for name in b_names if str(name).strip()]
            else:
                branch_failed = True
                status, message = UNREACHABLE, "Failed to list branches"
                log_fe_error(NODE, message, instance=member)
        etag = str(getattr(result, "etag", "") or "")
        if etag:
            self._etag, self._etag_url = etag, url
        elif message and not rate_limited:
            self._etag, self._etag_url = "", ""
        has_etag = bool(self._etag) and self._etag_url == url
        branch_has_etag = False
        if branch_result is not None:
            branch_etag = str(getattr(branch_result, "etag", "") or "")
            if branch_etag and not branch_failed:
                self._branch_etag, self._branch_etag_url = branch_etag, url
            elif branch_failed:
                self._branch_etag, self._branch_etag_url = "", ""
            branch_has_etag = bool(self._branch_etag) and self._branch_etag_url == url
        self._status = status
        self._error = message
        if names is not None:
            self._branches = names
            if self._branch not in names:
                self._branch = ""
            self._sync_parameters()
            self._publish()
        self.changed()
        wait = _budget_wait(
            result,
            failed=bool(message) and not rate_limited,
            rate_limited=rate_limited,
            has_etag=has_etag,
        )
        if branch_result is not None:
            wait = max(
                wait,
                _budget_wait(
                    branch_result,
                    failed=branch_failed,
                    rate_limited=branch_rate,
                    has_etag=branch_has_etag,
                ),
            )
        if not pending:
            self._schedule(wait)

    # --- private ----------------------------------------------------------

    def _sync_parameters(self) -> None:
        self._parameters[PARAM_GIT_URL] = self._url
        self._parameters[PARAM_BRANCH] = self._branch

    def _publish(self) -> None:
        self.emit_value("repo", self._url)
        self.emit_value("target", self._branch)
