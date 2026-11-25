"""Cursor Skill — pick a skill on the cabled repo and broadcast it.

REPO and TARGET come in on the left. The dropdown lists directories under
``.cursor/skills`` at that branch (GitHub's default branch when TARGET is
unplugged). A skill is a directory that contains ``SKILL.md``, including
nested ones. Choosing one broadcasts the file, prefixed with its name and
path, on the COMMAND pin. The choice is the ``SKILL`` parameter.

Reads go through ``samdesk_contracts.human_gate`` (``github_request``), so
ETag and rate-limit handling stay in that client. Nothing here reads the
local checkout.
"""

from __future__ import annotations

import base64
import queue
import threading
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, Mapping, Optional

import dearpygui.dearpygui as dpg
from samdesk_contracts import clear_fe_error, log_fe_error
from samdesk_contracts.chrome import (
    MUTED,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_PENDING,
    STATUS_WARN,
)
from samdesk_contracts.human_gate import (
    check_repo,
    github_request,
    parse_github_repo,
)
from samdesk_contracts.parameters import coerce_parameters
from samdesk_ui import layout
from samdesk_ui.cables import (
    add_command_pin,
    add_repo_pin,
    add_target_pin,
    broadcast_command,
    connected_repo,
    connected_target,
    current_graph,
)

import samdesk_contracts.human_gate as human_gate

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
_WAKE_SLICE_SEC = 0.25

MAX_DEPTH = 8
MAX_CALLS = 200

DEFAULT_WIDTH = layout.W_XL + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = (
    3 * layout.ROW_H
    + 2 * layout.ITEM_SPACING[1]
    + 2 * layout.NODE_PADDING[1]
)

_STATUS = {
    "idle": MUTED,
    "listing": STATUS_PENDING,
    "connected": STATUS_OK,
    "error": STATUS_FAIL,
    "rate limited": STATUS_WARN,
}
_LAMP_LEGEND = (
    "green: connected · blue: listing · "
    "orange: rate limited · red: error · grey: idle"
)

_LIVE: dict[str, "CursorSkill"] = {}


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
class _View:
    key: tuple[str, str]
    status: str
    skills: Optional[dict[str, str]]
    error: str
    etag: str
    wait: float
    not_modified: bool = False


class CursorSkill:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        values = coerce_parameters(parameters)
        self._skill = values.get(PARAM_SKILL, "").strip()
        self._names: list[str] = []
        self._bodies: dict[str, str] = {}
        self._command = ""
        self._url = ""
        self._ref = ""
        self._synced = False
        self._etag = ""
        self._etag_key: tuple[str, str] = ("", "")
        self._status = "idle"
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._ui_queue: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._poll_thread: Optional[threading.Thread] = None
        self._lamp_locked = False

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        self._root_tag = tag_prefix
        _ = width, height
        saved = self._skill

        # TARGET above the dropdown, REPO on the dropdown's left, COMMAND on
        # the right. The rows are the controls: an empty pin attribute is a
        # gap the layout check counts.
        target_pin = add_target_pin(tag_prefix, role="in", node=NODE, caption="")
        repo_pin = add_repo_pin(tag_prefix, role="in", node=NODE, caption="")
        command_pin = add_command_pin(tag_prefix, role="out", node=NODE, caption="")
        for pin in (target_pin, repo_pin, command_pin):
            for child in dpg.get_item_children(pin, 1) or ():
                dpg.configure_item(child, show=False)
        layout.tooltip(target_pin, "branch. unplugged uses the repo's default branch")
        layout.tooltip(repo_pin, "repository url")
        layout.tooltip(command_pin, "selected skill: one path line, then SKILL.md")

        with self._layout:
            repo_body = dpg.add_group(parent=repo_pin)
            dpg.bind_item_theme(repo_body, layout.node_body_theme())
            layout.list_row(
                repo_body,
                self._tag("skill_row"),
                [
                    (
                        "combo",
                        layout.FLEX,
                        self._tag("skill"),
                        {
                            "items": [saved] if saved else [],
                            "default_value": saved,
                            "callback": self._on_skill,
                            "tooltip": "skill at this repo and branch. its SKILL.md is the command",
                        },
                    ),
                    (
                        "lamp",
                        layout.LAMP,
                        self._tag("conn_light_dl"),
                        {
                            "dot": self._tag("conn_light"),
                            "color": MUTED,
                            "tooltip": _LAMP_LEGEND,
                        },
                    ),
                ],
            )

            command_body = dpg.add_group(parent=command_pin)
            dpg.bind_item_theme(command_body, layout.node_body_theme())
            # The word used to be its own row. The lamp carries it.
            layout.status_line(
                command_body,
                self._tag("status_text"),
                "idle",
                color=MUTED,
                show=False,
            )

        dpg.set_item_user_data(parent, self.attach())
        _LIVE[tag_prefix] = self
        self._set_status("idle")
        self._start()

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def attach(self):
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            bus.attach(
                key,
                evaluate=self.evaluate,
                apply_zoom=self._layout.apply_zoom,
                zoomable=self.zoomable_items(),
            )

        def close() -> None:
            self.shutdown()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def evaluate(self, dt: float) -> None:
        _ = dt
        self._drain()
        if self._lamp_locked:
            self._publish()
            return
        url, ref = self._cables()
        with self._lock:
            changed = (not self._synced) or (url, ref) != (self._url, self._ref)
            self._synced = True
            if changed:
                self._url = url
                self._ref = ref
                self._etag = ""
                self._etag_key = ("", "")
        if changed:
            self._names = []
            self._bodies = {}
            self._command = ""
            self._paint_combo()
            self._set_status("listing" if url else "idle")
            self._publish()
            self._wake.set()
            return
        self._publish()

    def _cables(self) -> tuple[str, str]:
        repo = connected_repo(self._root_tag)
        target = connected_target(self._root_tag)
        url = (repo or "").strip() if repo is not None else ""
        ref = (target or "").strip() if target is not None else ""
        return url, ref

    def list_skills(self) -> list[str]:
        """LIST_SKILLS. Names at the current REPO and TARGET."""
        return list(self._names)

    def select_skill(self, skill: str) -> bool:
        """SELECT_SKILL. Broadcast ``skill`` when it is one of LIST_SKILLS."""
        chosen = str(skill or "").strip()
        if chosen not in self._names:
            self._paint_combo()
            return False
        self._skill = chosen
        body = self._bodies.get(chosen)
        if body is not None:
            self._command = command_for(chosen, body)
        self._paint_combo()
        self._publish()
        return True

    def _on_skill(self, sender, app_data, user_data=None) -> None:
        _ = user_data
        chosen = "" if app_data is None else str(app_data).strip()
        if not self.select_skill(chosen) and dpg.does_item_exist(sender):
            shown = self._skill if self._skill in self._names else ""
            dpg.set_value(sender, shown)

    def _publish(self) -> None:
        broadcast_command(self._root_tag, self._command)

    def _paint_combo(self) -> None:
        tag = self._tag("skill")
        if not dpg.does_item_exist(tag):
            return
        names = list(self._names)
        shown = self._skill if self._skill in names else ""
        dpg.configure_item(tag, items=names)
        dpg.set_value(tag, shown)

    def _set_status(self, status: str) -> None:
        self._status = status if status in _STATUS else "idle"
        color = _STATUS[self._status]
        text = self._tag("status_text")
        if dpg.does_item_exist(text):
            dpg.set_value(text, self._status)
            dpg.configure_item(text, color=color)
        dot = self._tag("conn_light")
        if dpg.does_item_exist(dot):
            dpg.configure_item(dot, fill=color, color=color)
            dpg.set_item_user_data(dot, color)
        hover = f"{self._tag('conn_light_dl')}::hover"
        if dpg.does_item_exist(hover):
            layout.set_tooltip(hover, f"{self._status} · {_LAMP_LEGEND}")

    def _start(self) -> None:
        if self._poll_thread and self._poll_thread.is_alive():
            return
        self._stop.clear()
        self._poll_thread = threading.Thread(
            target=self._poll_loop, name="cursor-skill", daemon=True
        )
        self._poll_thread.start()

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            # Clear before the snapshot so a change during the read sets it again.
            self._wake.clear()
            try:
                view = self._poll_once()
            except Exception as exc:  # noqa: BLE001 — the lamp has to show the failure
                with self._lock:
                    key = (self._url, self._ref)
                view = _View(
                    key,
                    "error",
                    {},
                    str(exc) or "skill list failed",
                    "",
                    POLL_BACKOFF_SEC,
                )
            self._ui_queue.put(view)
            if self._wake.is_set() or self._stop.is_set():
                continue
            self._wait(view.wait)

    def _poll_once(self) -> _View:
        with self._lock:
            url, ref = self._url, self._ref
            etag = self._etag if self._etag_key == (url, ref) else ""
        key = (url, ref)
        if not url:
            return _View(key, "idle", {}, "", "", POLL_INTERVAL_SEC)
        parsed = parse_github_repo(url)
        if not parsed:
            return _View(key, "error", {}, "unsupported url", "", POLL_BACKOFF_SEC)
        owner, repo = parsed
        snap = load_skills(owner, repo, ref, if_none_match=etag)
        if snap.rate_limited:
            return _View(
                key,
                "rate limited",
                None,
                snap.error or "Rate limit exceeded",
                "",
                _next_wait(snap, failed=False),
            )
        if not snap.ok:
            return _View(
                key,
                "error",
                {},
                snap.error or "Connection failed",
                "",
                _next_wait(snap, failed=True),
            )
        if snap.not_modified:
            return _View(
                key,
                "connected",
                None,
                "",
                snap.etag,
                _next_wait(snap, failed=False),
                not_modified=True,
            )
        return _View(
            key,
            "connected",
            dict(snap.skills or {}),
            "",
            snap.etag,
            _next_wait(snap, failed=False),
        )

    def _apply(self, view: _View) -> None:
        if self._lamp_locked:
            return
        with self._lock:
            if (self._url, self._ref) != view.key:
                return
            if view.status == "connected" and view.etag:
                self._etag = view.etag
                self._etag_key = view.key
            elif view.status == "error":
                self._etag = ""
                self._etag_key = ("", "")
        if view.status == "idle":
            clear_fe_error(NODE, instance=self._root_tag)
            self._names = []
            self._bodies = {}
            self._command = ""
            self._paint_combo()
            self._set_status("idle")
        elif view.status == "error":
            self._names = []
            self._bodies = {}
            self._command = ""
            self._paint_combo()
            self._set_status("error")
            log_fe_error(
                NODE,
                view.error or "Connection failed",
                instance=self._root_tag,
            )
        elif view.status == "rate limited":
            self._set_status("rate limited")
            log_fe_error(NODE, "Rate limit exceeded", instance=self._root_tag)
        else:
            clear_fe_error(NODE, instance=self._root_tag)
            if view.skills is not None:
                self._bodies = dict(view.skills)
                self._names = sorted(view.skills)
                if self._skill not in self._names:
                    self._skill = ""
                self._paint_combo()
            if self._skill and self._skill in self._bodies:
                self._command = command_for(self._skill, self._bodies[self._skill])
            elif view.skills is not None:
                self._command = ""
            self._set_status("connected")
        self._publish()

    def _drain(self) -> None:
        while True:
            try:
                view = self._ui_queue.get_nowait()
            except queue.Empty:
                return
            if self._lamp_locked:
                continue
            self._apply(view)

    def _wait(self, seconds: float) -> None:
        deadline = time.monotonic() + max(0.0, seconds)
        while not self._stop.is_set():
            if self._wake.is_set():
                self._wake.clear()
                return
            left = deadline - time.monotonic()
            if left <= 0:
                return
            self._stop.wait(min(left, _WAKE_SLICE_SEC))

    def shutdown(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._poll_thread is not None:
            self._poll_thread.join(timeout=2.0)
            self._poll_thread = None
        _LIVE.pop(self._root_tag, None)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    CursorSkill(parameters).build_ui(
        parent, tag_prefix=tag_prefix, width=width, height=height
    )


def list_skills(tag_prefix: str) -> list[str]:
    """LIST_SKILLS on the hosted node. Empty when that tag is not hosted."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return []
    return node.list_skills()


def select_skill(tag_prefix: str, skill: str) -> bool:
    """SELECT_SKILL on the hosted node. False when it is not hosted."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return False
    return node.select_skill(skill)


def read_parameters(tag_prefix: str) -> dict[str, str]:
    node = _LIVE.get(tag_prefix)
    if node is None:
        return {}
    return {PARAM_SKILL: node._skill}


_PREVIEW = {
    "one": ("connected", ["setup-node"], "setup-node"),
    "many": ("connected", ["alpha", "beta", "gamma"], "beta"),
    "long": (
        "error",
        ["warehouse-handoff-checklist"],
        "warehouse-handoff-checklist",
    ),
}


def preview_fixtures(state: str) -> Optional[dict]:
    """Fake data for ``scripts/node_preview.py``. ``None``: state does not apply."""
    if state == "empty":
        return {}
    if state not in _PREVIEW:
        return None
    status, names, chosen = _PREVIEW[state]

    def feed(tag_prefix: str) -> None:
        node = _LIVE.get(tag_prefix)
        if node is None:
            return
        node._lamp_locked = True
        node._stop.set()
        node._wake.set()
        thread = node._poll_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        while True:
            try:
                node._ui_queue.get_nowait()
            except queue.Empty:
                break
        node._names = list(names)
        node._skill = chosen
        node._paint_combo()
        node._set_status(status)

    return {"parameters": {PARAM_SKILL: chosen}, "feed": feed}
