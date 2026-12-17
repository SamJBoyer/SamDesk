"""Work Stage model: a repo, a target, and a command leave as one work order (no Dear PyGui).

REPO, TARGET, and COMMAND arrive on value cables (``on_value``). A WHEN
arrival (``on_when``) is the only trigger: a value change and the logic tick
never dispatch, they only refresh the face note (``ready``, ``unplugged:
repo``, ``empty: target``). On WHEN, with all three non-empty, the model
posts one WORK hash on each cabled task stage (``emit_work``: a new order per
dispatch, ``wire.work.dispatch_to_inputs``). The hash is the contract Issue
Selector publishes: ``what`` and ``repo_url`` are the repo, a branch target
is ``ref``, and the command is ``instructions``. An issue reference on TARGET
(``#123`` or the issue URL) is the issue to act on, not the branch.

Combine and dedupe, all at WHEN:

- inputs equal to the order that reached a listener post nothing; the face
  says ``already sent`` (``published``);
- a trio posted while nothing listened (``undelivered``) and a trio Redis
  refused (``redis_gave_up``) are tried again by the next WHEN;
- with no task stage cabled the WHEN posts nothing and the face says
  ``no input``.

An unconnected required pin is ``unplugged``. A connected pin that carries an
empty value is ``empty``. A seated cable is never ``missing``.

A graph runner is the only host of this model; ``work_order_stage_app`` is its view on the
canvas, which draws the published state.
"""

from __future__ import annotations

import re
import time
from typing import Any, Mapping, Optional

from samdesk_contracts import load_parameter_names
from samdesk_contracts.human_gate import normalize_repo_url, parse_github_repo
from samdesk_contracts.runner.io_seam import HostIo
from samdesk_contracts.runner.model import ModelContext, NodeModel
from samdesk_contracts.wire.work import WorkUndelivered, WorkUnrouted

from work_order_stage_actions import ACTIONS, PINS

ROLES = ("repo", "target", "command")
WHEN_PIN = "when"
NOTE_NO_INPUT = "no input"
NOTE_REDIS = "redis down"
NOTE_UNDELIVERED = "not delivered"
NOTE_READY = "ready"
NOTE_ALREADY = "already sent"
WORD_UNPLUGGED = "unplugged"
WORD_EMPTY = "empty"

_ISSUE_HASH = re.compile(r"^#(\d+)$")
_ISSUE_URL = re.compile(
    r"^https?://[^/\s]+/.+/issues/(\d+)(?:[/?#].*)?$",
    re.IGNORECASE,
)

Trio = tuple[str, str, str]


def issue_number(target: str) -> str:
    """``#123`` or an issue URL → the number. A branch name → ``""``.

    ``feature/issues/41`` is a branch. Only a ``#`` number, or a URL whose
    path contains ``/issues/<number>``, is an issue reference.
    """
    text = str(target or "").strip()
    hashed = _ISSUE_HASH.match(text)
    if hashed:
        return hashed.group(1)
    if "://" not in text:
        return ""
    found = _ISSUE_URL.match(text)
    return found.group(1) if found else ""


def command_title(command: str) -> str:
    """First non-empty line of the command, stripped."""
    for line in str(command or "").splitlines():
        text = line.strip()
        if text:
            return text
    return ""


def canonical_repo(url: str) -> str:
    """GitHub URLs become ``https://github.com/owner/repo``. Anything else is kept."""
    text = str(url or "").strip()
    parsed = parse_github_repo(text)
    if not parsed:
        return text
    owner, repo = parsed
    return normalize_repo_url(text, owner, repo)


def missing_names(repo: str, target: str, command: str) -> tuple[str, ...]:
    values = {"repo": repo, "target": target, "command": command}
    return tuple(role for role in ROLES if not str(values[role] or "").strip())


def gap_line(word: str, names: tuple[str, ...] | list[str]) -> str:
    """One gap names that input (``unplugged: repo``). Several say the word alone; each row names itself."""
    names = tuple(names)
    if len(names) == 1:
        return f"{word}: {names[0]}"
    return word


def build_contract(repo: str, target: str, command: str) -> dict[str, Any]:
    """The WORK hash Issue Selector would post for this trio.

    ``what`` and ``repo_url`` are the repo. A branch is ``ref``. An issue
    reference is ``issue``, and the instructions name it before the command.
    ``title`` is the command's first line. ``auto_pr`` matches the dispatcher.
    """
    number = issue_number(target)
    body = str(command or "").strip()
    title = command_title(body)
    if number:
        instructions = f"Act on #{number}.\n\n{body}"
    else:
        instructions = body
    place = canonical_repo(repo)
    contract: dict[str, Any] = {
        "repo_url": place,
        "what": place,
        "title": title,
        "instructions": instructions,
        "auto_pr": True,
    }
    if number:
        contract["issue"] = number
    else:
        ref = str(target or "").strip()
        if ref:
            contract["ref"] = ref
    return contract


def publish_stamp(when: float | None = None) -> str:
    """Local time of a publish, hours and minutes."""
    moment = time.localtime() if when is None else time.localtime(when)
    return time.strftime("%H:%M", moment)


def _cable(value: Any) -> str:
    return str(value or "").strip()


class WorkOrderStageModel(HostIo, NodeModel):
    node_name = "WorkOrderStage"
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS
    # Keeps the face current as cables are seated and lifted. Never sends.
    tick_hz = 5.0

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self.inputs: dict[str, str] = {role: "" for role in ROLES}
        self.plugged: dict[str, bool] = {role: False for role in ROLES}
        self.when_plugged = False
        self.note = gap_line(WORD_UNPLUGGED, ROLES)
        self.sent_line = ""
        self.fault = ""
        self.publishes = 0
        # Last trio that reached a listener. A WHEN over the same trio posts nothing.
        self.published: Optional[Trio] = None
        # Posted, but nothing was listening. The next WHEN posts it again.
        self.undelivered: Optional[Trio] = None
        # Sink input ids of ``undelivered`` that have not taken it yet. A retry
        # posts to these only; the sinks that took the order are never sent it twice.
        self.pending_inputs: set[str] = set()
        # Redis refused this trio. The next WHEN dials again.
        self.redis_gave_up: Optional[Trio] = None
        # A WHEN just found the inputs unchanged and already delivered.
        self.already = False

    # --- state ------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        return {
            **{role: self.inputs[role] for role in ROLES},
            "plugged": {role: self.plugged[role] for role in ROLES},
            "note": self.note,
            "sent_line": self.sent_line,
            "fault": self.fault,
            "publishes": self.publishes,
            "published": list(self.published) if self.published else None,
            # A partial delivery survives a restart: the retry still skips the sinks that took it.
            "undelivered": list(self.undelivered) if self.undelivered else None,
            "pending_inputs": sorted(self.pending_inputs),
        }

    def restore(self, state: Mapping[str, Any]) -> None:
        self.sent_line = str(state.get("sent_line") or "")
        self.fault = str(state.get("fault") or "")
        try:
            self.publishes = max(0, int(state.get("publishes") or 0))
        except (TypeError, ValueError):
            self.publishes = 0
        published = state.get("published")
        if isinstance(published, (list, tuple)) and len(published) == 3:
            # A runner restarted mid-run must not post the same order again.
            self.published = tuple(str(part) for part in published)  # type: ignore[assignment]
        undelivered = state.get("undelivered")
        pending = state.get("pending_inputs")
        if (
            isinstance(undelivered, (list, tuple))
            and len(undelivered) == 3
            and isinstance(pending, (list, tuple))
            and pending
        ):
            self.undelivered = tuple(str(part) for part in undelivered)  # type: ignore[assignment]
            self.pending_inputs = {str(part) for part in pending}

    def start(self) -> None:
        self.refresh()

    # --- inputs -----------------------------------------------------------

    def on_value(self, pin: str, value: Any) -> None:
        if pin in self.inputs:
            self.inputs[pin] = _cable(value)
            self.refresh(read=False)

    def on_when(self, pin: str) -> None:
        if pin == WHEN_PIN:
            self.dispatch()

    def tick(self, dt: float) -> None:
        """A cable seated or lifted changes the face. Nothing is sent."""
        _ = dt
        self.refresh()

    # --- the face -----------------------------------------------------------

    def trio(self) -> Trio:
        return (self.inputs["repo"], self.inputs["target"], self.inputs["command"])

    def refresh(self, *, read: bool = True) -> None:
        """Re-read the cables and set the face note. Never sends."""
        before = (self.note, self.fault, dict(self.plugged), dict(self.inputs))
        self._read(read)
        self._note()
        if (self.note, self.fault, self.plugged, self.inputs) != before:
            self.changed()

    def _read(self, read: bool) -> None:
        for role in ROLES:
            self.plugged[role] = bool(self.connected(role))
            if read:
                self.inputs[role] = _cable(self.read(role)) if self.plugged[role] else ""
        self.when_plugged = bool(self.connected(WHEN_PIN))

    def _gaps(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        unplugged = tuple(role for role in ROLES if not self.plugged[role])
        empty = tuple(role for role in ROLES if self.plugged[role] and not self.inputs[role])
        return unplugged, empty

    def _note(self) -> None:
        unplugged, empty = self._gaps()
        trio = self.trio()
        if trio != self.published:
            self.already = False
        if unplugged:
            self.note = gap_line(WORD_UNPLUGGED, unplugged)
        elif empty:
            self.note = gap_line(WORD_EMPTY, empty)
        elif not command_title(trio[2]):
            self.note = gap_line(WORD_EMPTY, ("command",))
        elif not self.when_plugged:
            self.note = gap_line(WORD_UNPLUGGED, (WHEN_PIN,))
        elif trio == self.published:
            self.note = NOTE_ALREADY if self.already else self.sent_line
            self.fault = ""
        elif trio == self.undelivered:
            self.note = NOTE_UNDELIVERED
        elif trio == self.redis_gave_up:
            self.note = NOTE_REDIS
        elif not self.connected("work_order"):
            self.note = NOTE_NO_INPUT
        else:
            self.note = NOTE_READY

    # --- dispatch: WHEN only ---------------------------------------------------

    def dispatch(self) -> None:
        """A WHEN arrived. Read the cables and send one order, or say why not."""
        self.already = False
        self._read(True)
        trio = self.trio()
        unplugged, empty = self._gaps()
        if unplugged or empty or not command_title(trio[2]):
            pass
        elif trio == self.published:
            self.already = True
        else:
            self._publish(trio)
        self._note()
        self.changed()

    def _publish(self, triple: Trio) -> None:
        if not self.connected("work_order"):
            return
        contract = build_contract(*triple)
        retry = triple == self.undelivered and bool(self.pending_inputs)
        try:
            if retry:
                self.emit_work("work_order", contract, only=set(self.pending_inputs))
            else:
                self.emit_work("work_order", contract)
        except WorkUndelivered as exc:
            self.undelivered = triple
            if exc.missed_inputs:
                self.pending_inputs = set(exc.missed_inputs)
            elif not retry:
                self.pending_inputs = set()
            self.fault = f"not delivered — {exc}"
            return
        except WorkUnrouted:
            if not retry:
                return
            # Every sink still owed the order is uncabled; the rest already have it.
        except Exception as exc:  # noqa: BLE001 - Redis refused: the face says so
            self.redis_gave_up = triple
            self.fault = f"redis down — {exc}"
            return
        self._mark_published(triple)

    def _mark_published(self, triple: Trio) -> None:
        self.pending_inputs = set()
        self.published = triple
        self.undelivered = None
        self.redis_gave_up = None
        self.publishes += 1
        self.sent_line = f"sent {publish_stamp()}"
        self.fault = ""
