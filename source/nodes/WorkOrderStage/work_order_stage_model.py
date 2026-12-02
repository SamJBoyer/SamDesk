"""Work Stage model: a repo, a target, and a command leave as one work order (no Dear PyGui).

REPO, TARGET, and COMMAND arrive on value cables (``on_value``). When all
three are non-empty, and that trio is not the one already published, the
model posts one WORK hash on each cabled task stage (``emit_work``: a new
order per input, ``wire.work.dispatch_to_inputs``). The same trio again
publishes nothing. The hash is the contract Issue Selector publishes:
``what`` and ``repo_url`` are the repo, a branch target is ``ref``, and the
command is ``instructions``. An issue reference on TARGET (``#123`` or the
issue URL) is the issue to act on, not the branch.

Combine and dedupe:

- a trio that reached a listener is not posted again (``published``);
- a trio posted while nothing listened is not posted again until an input
  changes (``undelivered``);
- a trio Redis refused is not retried until an input changes
  (``redis_gave_up``);
- with no task stage cabled the trio waits; the logic tick tries again, so
  cabling WORK_ORDER later publishes it.

A graph runner hosts this model headless; until the cutover the canvas hosts
it too (``work_order_stage_app``), and that copy follows the passive-copy
rule (:class:`~samdesk_contracts.runner.canvas_copy.CanvasCopy`).
"""

from __future__ import annotations

import re
import time
from typing import Any, Mapping, Optional

from samdesk_contracts import load_parameter_names
from samdesk_contracts.human_gate import normalize_repo_url, parse_github_repo
from samdesk_contracts.runner.canvas_copy import CanvasCopy
from samdesk_contracts.runner.model import ModelContext, NodeModel
from samdesk_contracts.wire.work import WorkUndelivered, WorkUnrouted

from work_order_stage_actions import ACTIONS, PINS

ROLES = ("repo", "target", "command")
NOTE_NO_INPUT = "no input"
NOTE_REDIS = "redis down"
NOTE_UNDELIVERED = "not delivered"
PASSIVE_NOTE = "view only · runner {graph} runs this stage"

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


def needs_line(missing: tuple[str, ...] | list[str]) -> str:
    """One gap names that input. Several say ``waiting``; each row names itself."""
    names = tuple(missing)
    if len(names) == 1:
        return f"needs {names[0]}"
    return "waiting"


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


class WorkOrderStageModel(CanvasCopy, NodeModel):
    node_name = "WorkOrderStage"
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS
    # Retries a trio that waits for a WORK_ORDER cable.
    tick_hz = 5.0
    PASSIVE_NOTE = PASSIVE_NOTE

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self.inputs: dict[str, str] = {role: "" for role in ROLES}
        self.note = needs_line(ROLES)
        self.sent_line = ""
        self.fault = ""
        self.publishes = 0
        # Last trio that reached a listener. The same trio publishes nothing.
        self.published: Optional[Trio] = None
        # Posted, but nothing was listening. Do not post that trio again.
        self.undelivered: Optional[Trio] = None
        # Redis refused this trio. Do not dial again until the inputs change.
        self.redis_gave_up: Optional[Trio] = None

    # --- state ------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        return {
            **{role: self.inputs[role] for role in ROLES},
            "note": self.note,
            "sent_line": self.sent_line,
            "fault": self.fault,
            "publishes": self.publishes,
            "published": list(self.published) if self.published else None,
            "passive": self.passive,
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

    def start(self) -> None:
        for role in ROLES:
            self.inputs[role] = _cable(self.read(role))
        self.consider()

    # --- inputs -----------------------------------------------------------

    def on_value(self, pin: str, value: Any) -> None:
        if pin in self.inputs:
            self.inputs[pin] = _cable(value)
            self.consider()

    def tick(self, dt: float) -> None:
        _ = dt
        self.consider()

    def on_passive(self, reason: str) -> None:
        if reason:
            self.note = reason
        else:
            self.consider()

    # --- combine and dedupe ------------------------------------------------

    def trio(self) -> Trio:
        return (self.inputs["repo"], self.inputs["target"], self.inputs["command"])

    def consider(self) -> None:
        before = (self.note, self.fault)
        self._consider()
        if (self.note, self.fault) != before:
            self.changed()

    def _consider(self) -> None:
        repo, target, command = triple = self.trio()
        missing = missing_names(repo, target, command)
        if missing or not command_title(command):
            self.note = needs_line(missing or ("command",))
            return
        if triple == self.published:
            self.note = self.sent_line
            self.fault = ""
            return
        if triple == self.undelivered:
            self.note = NOTE_UNDELIVERED
            return
        if triple == self.redis_gave_up:
            self.note = NOTE_REDIS
            return
        self._publish(triple)

    def _publish(self, triple: Trio) -> None:
        if not self.connected("work_order"):
            self.note = NOTE_NO_INPUT
            return
        if self.acting_passive():
            self.note = self.passive
            return
        contract = build_contract(*triple)
        try:
            self.emit_work("work_order", contract)
        except WorkUndelivered as exc:
            self.undelivered = triple
            self.note = NOTE_UNDELIVERED
            self.fault = f"not delivered — {exc}"
            return
        except WorkUnrouted:
            self.note = NOTE_NO_INPUT
            return
        except Exception as exc:  # noqa: BLE001 - Redis refused: the face says so
            self.redis_gave_up = triple
            self.note = NOTE_REDIS
            self.fault = f"redis down — {exc}"
            return
        self.published = triple
        self.undelivered = None
        self.redis_gave_up = None
        self.publishes += 1
        self.sent_line = f"sent {publish_stamp()}"
        self.note = self.sent_line
        self.fault = ""
        self.changed()
