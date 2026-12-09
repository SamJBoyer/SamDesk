"""Cursor Skill model: the repo's skills at the target branch, with no display.

A graph runner hosts it headless; until the canvas is a viewer the canvas
hosts the same class (``samdesk_ui.hosted_model``) and ``cursor_skill_app`` is
its view. ``source/contracts/redis/runner.md`` ("Node model") is the contract.

REPO and TARGET come in on the left. The model lists directories under
``.cursor/skills`` at that branch (GitHub's default branch when TARGET is
unplugged). A skill is a directory that contains ``SKILL.md``, including
nested ones. Choosing one writes the file, prefixed with its name and path,
on the COMMAND pin. The choice is the ``SKILL`` parameter.

A read is a worker job (``ctx.port.submit``); the next read is a timer
(``ctx.port.call_later``) whose delay comes from the budget fields of the last
answer. Reads go through ``samdesk_contracts.human_gate`` (``github_request``),
so ETag and rate-limit handling stay in that client. Nothing here reads the
local checkout.
"""

from __future__ import annotations

import base64
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from samdesk_contracts import clear_fe_error, load_parameter_names, log_fe_error
from samdesk_contracts.human_gate import (
    check_repo,
    github_request,
    parse_github_repo,
)
from samdesk_contracts.runner.model import Cancel, ModelContext, NodeModel

import samdesk_contracts.human_gate as human_gate

from cursor_skill_actions import ACTIONS, PINS

PARAM_SKILL = "SKILL"
SKILL_DIR = ".cursor/skills"
SKILL_FILE = "SKILL.md"
NODE = "CursorSkill"

# Same cadence as the repo lamp: a conditional check stays short, a failure
# or a low remaining budget waits, a rate limit waits until reset.
POLL_INTERVAL_SEC = 3.0
POLL_BACKOFF_SEC = 60.0
POLL_MAX_BACKOFF_SEC = 3600.0
RATE_LIMIT_SLOW_BELOW = 100

MAX_DEPTH = 8
MAX_CALLS = 200

def command_for(name: str, body: str) -> str:
    """COMMAND text: one line naming the skill and its path, then ``SKILL.md``."""
    path = f"{SKILL_DIR}/{name}/{SKILL_FILE}"
    return f"skill {name} · {path}\n{body}"


@dataclass
class SkillSnapshot:
    """One contents read of ``.cursor/skills``.

    ``skills`` is ``None`` when the tree is unchanged (``not_modified``) or
    the call failed. On success it maps a skill name to the ``SKILL.md`` text.
    """

    ok: bool
    skills: Optional[dict[str, str]]
    error: str = ""
    etag: str = ""
    rate_limited: bool = False
    not_modified: bool = False
    remaining: Optional[int] = None
    reset_at: Optional[int] = None
    retry_after: Optional[float] = None


class _Stop(Exception):
    """The walk cannot continue. ``snap`` is what the caller should return."""

    def __init__(self, snap: SkillSnapshot) -> None:
        self.snap = snap


class _Budget:
    def __init__(self) -> None:
        self.used = 0

    def take(self) -> None:
        self.used += 1
        if self.used > MAX_CALLS:
            raise _Stop(_fail("skill tree is too wide"))


def _client(api: Any) -> Any:
    if api is not None:
        return api
    current = getattr(human_gate, "github_request", None)
    return current or github_request


def _contents_path(owner: str, repo: str, path: str) -> str:
    parts = ["repos", owner, repo, "contents"]
    parts.extend(segment for segment in path.split("/") if segment)
    return "/" + "/".join(urllib.parse.quote(segment, safe="") for segment in parts)


def _meta(result: object) -> dict[str, Any]:
    return {
        "etag": str(getattr(result, "etag", "") or ""),
        "remaining": getattr(result, "remaining", None),
        "reset_at": getattr(result, "reset_at", None),
        "retry_after": getattr(result, "retry_after", None),
        "not_modified": bool(getattr(result, "not_modified", False)),
        "rate_limited": bool(getattr(result, "rate_limited", False)),
    }


def _fail(error: str, result: object = None, *, rate_limited: bool = False) -> SkillSnapshot:
    meta = _meta(result) if result is not None else {}
    limited = rate_limited or bool(meta.get("rate_limited"))
    return SkillSnapshot(
        ok=False,
        skills=None,
        error="Rate limit exceeded" if limited else (error or "Connection failed"),
        etag="",
        rate_limited=limited,
        remaining=meta.get("remaining"),
        reset_at=meta.get("reset_at"),
        retry_after=meta.get("retry_after"),
    )


def _is_http_404(error: str) -> bool:
    return "404" in (error or "")


def _skipped(name: str) -> bool:
    return not name or name.startswith(".") or name == "__pycache__"


def _entries(payload: Any) -> list[tuple[str, str]]:
    if not isinstance(payload, list):
        return []
    found: list[tuple[str, str]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        kind = str(item.get("type") or "").strip()
        if name:
            found.append((name, kind))
    return found


def _file_text(payload: Any) -> str:
    if not isinstance(payload, dict) or str(payload.get("type") or "") != "file":
        raise ValueError("not a file")
    encoding = str(payload.get("encoding") or "")
    content = payload.get("content")
    if encoding == "base64":
        try:
            raw = base64.b64decode(str(content or ""), validate=False)
        except (ValueError, TypeError) as exc:
            raise ValueError("skill file is not base64") from exc
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("skill file is not utf-8") from exc
    if content is None:
        raise ValueError("skill file has no content")
    return str(content)


def _unpack(result: object) -> tuple[bool, Any, str]:
    try:
        ok, payload, err = result  # type: ignore[misc]
    except (TypeError, ValueError) as exc:
        raise _Stop(_fail("Invalid GitHub response")) from exc
    return bool(ok), payload, str(err or "")


def _get(
    client: Any,
    owner: str,
    repo: str,
    path: str,
    ref: str,
    *,
    if_none_match: str = "",
) -> object:
    kwargs: dict[str, Any] = {}
    if ref:
        kwargs["query"] = {"ref": ref}
    match = (if_none_match or "").strip()
    if match:
        kwargs["if_none_match"] = match
    return client("GET", _contents_path(owner, repo, path), **kwargs)


def _raise_http(result: object, error: str) -> None:
    meta = _meta(result)
    if meta["rate_limited"] or "rate limit" in error.lower():
        raise _Stop(_fail(error or "Rate limit exceeded", result, rate_limited=True))
    raise _Stop(_fail(error or "Connection failed", result))


def _read_response(
    client: Any,
    owner: str,
    repo: str,
    path: str,
    ref: str,
    budget: _Budget,
    *,
    if_none_match: str = "",
) -> tuple[object, Any]:
    budget.take()
    result = _get(
        client, owner, repo, path, ref, if_none_match=if_none_match
    )
    meta = _meta(result)
    # Only the skills root sends If-None-Match. A nested 304 is not a list.
    if meta["not_modified"]:
        raise _Stop(_fail("unexpected not-modified response", result))
    ok, payload, err = _unpack(result)
    if meta["rate_limited"] or (not ok and "rate limit" in err.lower()):
        _raise_http(result, err or "Rate limit exceeded")
    if not ok:
        _raise_http(result, err)
    return result, payload


def _walk(
    client: Any,
    owner: str,
    repo: str,
    ref: str,
    path: str,
    rel: str,
    payload: Any,
    depth: int,
    budget: _Budget,
) -> dict[str, str]:
    if depth > MAX_DEPTH:
        raise _Stop(_fail("skill tree is too deep"))
    if not isinstance(payload, list):
        raise _Stop(_fail("skill path is not a directory"))
    found: dict[str, str] = {}
    has_skill = False
    subdirs: list[str] = []
    for name, kind in _entries(payload):
        if kind == "file" and name == SKILL_FILE:
            has_skill = True
        elif kind == "dir" and not _skipped(name):
            subdirs.append(name)
    if has_skill and rel:
        _file_result, file_payload = _read_response(
            client, owner, repo, f"{path}/{SKILL_FILE}", ref, budget
        )
        try:
            found[rel] = _file_text(file_payload)
        except ValueError as exc:
            raise _Stop(_fail(str(exc))) from exc
    for name in subdirs:
        child_rel = f"{rel}/{name}" if rel else name
        child_path = f"{path}/{name}"
        _child_result, child_payload = _read_response(
            client, owner, repo, child_path, ref, budget
        )
        found.update(
            _walk(
                client,
                owner,
                repo,
                ref,
                child_path,
                child_rel,
                child_payload,
                depth + 1,
                budget,
            )
        )
    return found


def _missing_root(client: Any, owner: str, repo: str, err: str, result: object) -> SkillSnapshot:
    """A 404 on the skills directory is an empty list when the repo itself exists."""
    repo_result = check_repo(owner, repo, api=client)
    try:
        repo_ok, repo_err = repo_result
    except (TypeError, ValueError):
        return _fail("Invalid GitHub response", repo_result)
    meta = _meta(repo_result)
    if meta["rate_limited"] or "rate limit" in str(repo_err or "").lower():
        return _fail(str(repo_err or err), repo_result, rate_limited=True)
    if not repo_ok:
        return _fail(str(repo_err or err or "Connection failed"), repo_result)
    root = _meta(result)
    return SkillSnapshot(
        ok=True,
        skills={},
        etag=str(root.get("etag") or ""),
        remaining=root.get("remaining"),
        reset_at=root.get("reset_at"),
        retry_after=root.get("retry_after"),
    )


def load_skills(
    owner: str,
    repo: str,
    ref: str = "",
    *,
    if_none_match: str = "",
    api: Any = None,
) -> SkillSnapshot:
    """Skills under ``.cursor/skills`` at ``ref``.

    An empty ``ref`` omits the query, so GitHub uses the default branch.
    ``skills`` is ``None`` on a conditional 304. A missing skills directory
    on a repo GitHub can see is an empty map, not an error.
    """
    client = _client(api)
    budget = _Budget()
    try:
        budget.take()
    except _Stop as stopped:
        return stopped.snap
    result = _get(
        client,
        owner,
        repo,
        SKILL_DIR,
        ref,
        if_none_match=if_none_match,
    )
    meta = _meta(result)
    if meta["not_modified"]:
        return SkillSnapshot(
            ok=True,
            skills=None,
            etag=meta["etag"] or (if_none_match or "").strip(),
            not_modified=True,
            remaining=meta["remaining"],
            reset_at=meta["reset_at"],
            retry_after=meta["retry_after"],
        )
    try:
        ok, payload, err = _unpack(result)
    except _Stop as stopped:
        return stopped.snap
    if meta["rate_limited"] or (not ok and "rate limit" in err.lower()):
        return _fail(err or "Rate limit exceeded", result, rate_limited=True)
    if not ok:
        if _is_http_404(err):
            return _missing_root(client, owner, repo, err, result)
        return _fail(err or "Connection failed", result)
    try:
        skills = _walk(client, owner, repo, ref, SKILL_DIR, "", payload, 1, budget)
    except _Stop as stopped:
        return stopped.snap
    return SkillSnapshot(
        ok=True,
        skills=skills,
        etag=meta["etag"],
        remaining=meta["remaining"],
        reset_at=meta["reset_at"],
        retry_after=meta["retry_after"],
    )


def _next_wait(snap: SkillSnapshot, *, failed: bool) -> float:
    """Seconds until the next contents read, from the client's budget fields."""
    if snap.rate_limited:
        now = time.time()
        reset = snap.reset_at
        if isinstance(reset, (int, float)) and not isinstance(reset, bool):
            wait = float(reset) - now
            if wait > 0:
                return _clamp_wait(wait)
        delay = snap.retry_after
        if isinstance(delay, (int, float)) and not isinstance(delay, bool) and delay > 0:
            return _clamp_wait(float(delay))
        return POLL_BACKOFF_SEC
    if failed:
        return POLL_BACKOFF_SEC
    left = snap.remaining
    if (
        isinstance(left, (int, float))
        and not isinstance(left, bool)
        and left < RATE_LIMIT_SLOW_BELOW
        and not (snap.etag or snap.not_modified)
    ):
        return POLL_BACKOFF_SEC
    return POLL_INTERVAL_SEC


def _clamp_wait(seconds: float) -> float:
    if seconds < POLL_INTERVAL_SEC:
        return POLL_INTERVAL_SEC
    if seconds > POLL_MAX_BACKOFF_SEC:
        return POLL_MAX_BACKOFF_SEC
    return seconds


@dataclass
class _Read:
    """What one worker read found, as the model applies it."""

    key: tuple[str, str]
    status: str
    skills: Optional[dict[str, str]]
    error: str
    etag: str
    wait: float


IDLE = "idle"
LISTING = "listing"
CONNECTED = "connected"
ERROR = "error"
RATE_LIMITED = "rate limited"
STATUSES = (IDLE, LISTING, CONNECTED, ERROR, RATE_LIMITED)


def read_skills(url: str, ref: str, etag: str) -> _Read:
    """One read, on a worker: ``url`` at ``ref``, conditional on ``etag``."""
    key = (url, ref)
    parsed = parse_github_repo(url)
    if not parsed:
        return _Read(key, ERROR, {}, "unsupported url", "", POLL_BACKOFF_SEC)
    owner, repo = parsed
    snap = load_skills(owner, repo, ref, if_none_match=etag)
    if snap.rate_limited:
        return _Read(
            key,
            RATE_LIMITED,
            None,
            snap.error or "Rate limit exceeded",
            "",
            _next_wait(snap, failed=False),
        )
    if not snap.ok:
        return _Read(
            key,
            ERROR,
            {},
            snap.error or "Connection failed",
            "",
            _next_wait(snap, failed=True),
        )
    if snap.not_modified:
        return _Read(key, CONNECTED, None, "", snap.etag, _next_wait(snap, failed=False))
    return _Read(
        key,
        CONNECTED,
        dict(snap.skills or {}),
        "",
        snap.etag,
        _next_wait(snap, failed=False),
    )


class CursorSkillModel(NodeModel):
    """Lists the skills at the cabled repo and branch and broadcasts the chosen one."""

    node_name = NODE
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self._skill = self._parameters.get(PARAM_SKILL, "").strip()
        self._names: list[str] = []
        self._bodies: dict[str, str] = {}
        self._command = ""
        self._url = ""
        self._ref = ""
        self._status = IDLE
        self._error = ""
        self._etag = ""
        self._etag_key: tuple[str, str] = ("", "")
        self._started = False
        self._timer: Optional[Cancel] = None
        self._inflight = False
        self._recheck = False
        self._parameters[PARAM_SKILL] = self._skill

    # --- state ------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        return {
            "url": self._url,
            "ref": self._ref,
            "skills": list(self._names),
            "skill": self._skill,
            "status": self._status,
            "error": self._error,
        }

    def restore(self, state: Mapping[str, Any]) -> None:
        """Nothing a reload must keep: the cables and the next read decide the list."""

    # --- lifecycle --------------------------------------------------------

    def start(self) -> None:
        self._started = True
        self._sync(force=True)

    def stop(self) -> None:
        self._started = False
        self._cancel()

    def on_value(self, pin: str, value: Any) -> None:
        if pin in ("repo", "target"):
            self._sync()

    def on_parameters(self, changed: Mapping[str, str]) -> None:
        if PARAM_SKILL in changed:
            chosen = str(changed[PARAM_SKILL] or "").strip()
            if chosen in self._names:
                self.select_skill(chosen)
            else:
                self._skill = chosen
                self._parameters[PARAM_SKILL] = chosen

    # --- actions ----------------------------------------------------------

    def list_skills(self) -> list[str]:
        """LIST_SKILLS. Names at the current REPO and TARGET."""
        return list(self._names)

    def select_skill(self, skill: str) -> bool:
        """SELECT_SKILL. Broadcast ``skill`` when it is one of LIST_SKILLS."""
        chosen = str(skill or "").strip()
        if chosen not in self._names:
            self.changed()
            return False
        self._skill = chosen
        self._parameters[PARAM_SKILL] = chosen
        body = self._bodies.get(chosen)
        if body is not None:
            self._command = command_for(chosen, body)
        self._publish()
        self.changed()
        return True

    # --- cables and the poll ------------------------------------------------

    def _cables(self) -> tuple[str, str]:
        repo, target = self.read("repo"), self.read("target")
        url = ""
        ref = ""
        if isinstance(repo, Mapping):
            url = str(repo.get("repo_url") or "").strip()
        elif repo is not None:
            url = str(repo).strip()
        if isinstance(target, Mapping):
            ref = str(target.get("ref") or "").strip()
        elif target is not None:
            ref = str(target).strip()
        return url, ref

    def _sync(self, *, force: bool = False) -> None:
        """Re-list when REPO or TARGET changed (or on start)."""
        url, ref = self._cables()
        if not force and (url, ref) == (self._url, self._ref):
            return
        self._url, self._ref = url, ref
        self._etag, self._etag_key = "", ("", "")
        self._names, self._bodies, self._command = [], {}, ""
        self._error = ""
        self._status = LISTING if url else IDLE
        if not url:
            clear_fe_error(NODE, instance=self.ctx.member_id)
        self._publish()
        self.changed()
        if url:
            if self._inflight:
                self._recheck = True
            else:
                self._schedule(0.0)
        else:
            self._cancel()

    def _cancel(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _schedule(self, delay: float) -> None:
        self._cancel()
        if self._started and self._url:
            self._timer = self.ctx.port.call_later(max(0.0, delay), self._poll)

    def _poll(self) -> None:
        self._timer = None
        if not self._started or not self._url:
            return
        if self._inflight:
            self._recheck = True
            return
        url, ref = self._url, self._ref
        etag = self._etag if self._etag_key == (url, ref) else ""
        self._inflight = True
        self.ctx.port.submit(
            lambda: read_skills(url, ref, etag),
            on_done=self._applied,
            on_error=lambda exc: self._applied(
                _Read(
                    (url, ref),
                    ERROR,
                    {},
                    str(exc) or "skill list failed",
                    "",
                    POLL_BACKOFF_SEC,
                )
            ),
        )

    def _applied(self, read: _Read) -> None:
        self._inflight = False
        again, self._recheck = self._recheck, False
        if not self._started:
            return
        if (self._url, self._ref) != read.key:
            self._schedule(0.0)
            return
        if read.status == CONNECTED and read.etag:
            self._etag, self._etag_key = read.etag, read.key
        elif read.status == ERROR:
            self._etag, self._etag_key = "", ("", "")
        member = self.ctx.member_id
        self._error = read.error if read.status != CONNECTED else ""
        if read.status == ERROR:
            self._names, self._bodies, self._command = [], {}, ""
            log_fe_error(NODE, read.error or "Connection failed", instance=member)
        elif read.status == RATE_LIMITED:
            log_fe_error(NODE, "Rate limit exceeded", instance=member)
        else:
            clear_fe_error(NODE, instance=member)
            if read.skills is not None:
                self._bodies = dict(read.skills)
                self._names = sorted(read.skills)
                if self._skill not in self._names:
                    self._skill = ""
                    self._parameters[PARAM_SKILL] = ""
            if self._skill and self._skill in self._bodies:
                self._command = command_for(self._skill, self._bodies[self._skill])
            elif read.skills is not None:
                self._command = ""
        self._status = read.status
        self._publish()
        self.changed()
        self._schedule(0.0 if again else read.wait)

    def _publish(self) -> None:
        self.emit_value("command", self._command)
