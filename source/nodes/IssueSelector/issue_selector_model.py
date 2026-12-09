"""Issue Selector model: labeled issues, the output ring, claims, and WHEN, with no display.

A graph runner hosts it headless; until the canvas is a viewer the canvas hosts
the same class (``samdesk_ui.hosted_model``) and ``issue_selector_app`` is its
view. ``source/contracts/redis/runner.md`` ("Node model", "Boards") is the
contract; ``samdesk_contracts.runner.board.BoardModel`` is the shared half.

The board lists open issues carrying ``ISSUE_LABEL`` on the REPO cable's repo.
A poll (the WHEN input, ``POLL_REMOTE``) reads them on a worker, with the
claims in Redis (``samdesk_contracts.wire.claims``): a ticket a factory holds,
or one this model sent in the last 15 minutes, is not offered.

The output ring (``MUX``: ``work_order``, ``command``, ``target``) picks what a
press does. WORK_ORDER dispatches a work hash (the cabled TARGET is ``ref``)
and claims the ticket. COMMAND writes the issue text, TARGET writes ``#N``;
neither claims. A press that sent fires WHEN after that output, never before.
The parked ring positions take no cable (``pin_live``).
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Any, Mapping, Optional

import redis
from samdesk_contracts import load_parameter_names
from samdesk_contracts.actions import ActionParam, NodeAction
from samdesk_contracts.chrome import (
    CONNECTION_LAMP_TIP,
    MUTED,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_PENDING,
    STATUS_WARN,
)
from samdesk_contracts.human_gate import (  # noqa: F401 - check_repo and the list readers are io names
    LABEL_AGENT_READY,
    check_repo,
    extract_issue_pictures,
    list_labeled_issues,
    list_repo_labels,
    normalize_repo_url,
    parse_github_repo,
)
from samdesk_contracts.node_logging import log_fe_error
from samdesk_contracts.runner.board import (
    CONN_CONNECTED,
    CONN_ERROR,
    CONN_OFF,
    BoardModel,
    depth_input,
    row_id,
    sent_ages,
    sent_from_ages,
)
from samdesk_contracts.runner.model import ModelContext
from samdesk_contracts.supervisor_client import redis_connect  # noqa: F401 - an io name
from samdesk_contracts.wire.claims import (  # noqa: F401 - issue_claims is an io name
    CLAIMED,
    FAILED,
    SESSION_CLAIM_TTL_SEC,
    SessionOrders,
    issue_claims,
)
from samdesk_contracts.wire.work import WorkUndelivered, WorkUnrouted

from issue_selector_actions import ACTIONS, PINS

NODE = "IssueSelector"
DEFAULT_LABEL = LABEL_AGENT_READY
PARAM_ISSUE_LABEL = "ISSUE_LABEL"
PARAM_MAX_DEPTH = "MAX_DEPTH"
PARAM_MUX = "MUX"

# Clockwise from the top. WORK_ORDER is first so a saved graph with no MUX
# keeps today's dispatch path.
OUTPUTS: tuple[tuple[str, str], ...] = (
    ("work_order", "work_order"),
    ("command", "command"),
    ("target", "target"),
)
MODE_LABEL = {
    "work_order": "WORK_ORDER",
    "command": "COMMAND",
    "target": "TARGET",
}


@dataclass
class IssueTicket:
    id: int
    name: str
    body: str
    url: str
    failed: bool = False
    reason: str = ""


def saved_mode(raw: object) -> str:
    """The ``MUX`` parameter as a ring position; ``work_order`` when it is not one."""
    text = str(raw or "").strip().lower()
    return text if text in MODE_LABEL else "work_order"


def _repo_url_from_cable(value: object) -> str:
    if isinstance(value, Mapping):
        return str(value.get("repo_url") or "").strip()
    return str(value or "").strip()


def _target_from_cable(value: object) -> str:
    if isinstance(value, Mapping):
        ref = str(value.get("ref") or "").strip()
        if ref:
            return ref
        issue = str(value.get("issue") or "").strip().lstrip("#")
        return f"#{issue}" if issue else ""
    return str(value or "").strip()


def issue_command(ticket: IssueTicket) -> str:
    """The text COMMAND mode sends: the title, a blank line, the body."""
    title = (ticket.name or "").strip()
    body = (ticket.body or "").strip()
    if title and body:
        return f"{title}\n\n{body}"
    return title or body


def ticket_tip(ticket: IssueTicket) -> str:
    """The issue name. A failed run adds the reason. There is no lamp."""
    name = ticket.name or ""
    if not ticket.failed:
        return name
    reason = ticket.reason or "agent failed"
    return f"{name}\n{reason}" if name else reason


def labeled_tickets(
    io: Any,
    owner: str,
    repo: str,
    label: str,
    client: Any,
    sent: set[str],
) -> tuple[bool, list[IssueTicket], Optional[str], bool]:
    """``(ok, tickets, error, client_failed)``: the labeled issues no one holds.

    Worker side. ``io(name)`` resolves the GitHub and claims readers. Without
    Redis the board cannot tell a taken ticket from a free one, and offering a
    taken one would start a second agent on it, so it lists nothing.
    """
    ok, issues, err = io("list_labeled_issues")(owner, repo, label)
    if not ok:
        return False, [], err, False
    if client is None:
        return False, [], "Redis unavailable — cannot tell which tickets are taken", False
    try:
        claims = io("issue_claims")(client, owner, repo, sent)
    except (redis.RedisError, OSError) as exc:
        return False, [], f"Redis read failed: {exc}", True
    tickets: list[IssueTicket] = []
    for issue in issues:
        state, reason = claims.get(issue.number, ("", ""))
        if state == CLAIMED:
            continue
        tickets.append(
            IssueTicket(
                id=issue.number,
                name=issue.title,
                body=issue.body,
                url="",
                failed=state == FAILED,
                reason=reason,
            )
        )
    return True, tickets, None, False


INPUTS: tuple[NodeAction, ...] = (
    depth_input("issue_selector_model"),
    NodeAction(
        name="set_mode",
        fn="issue_selector_model.set_mode",
        summary="The output ring stepped (the canvas cut that position's cables).",
        params=(
            ActionParam("mode", "str", "work_order, command, or target.", enum=tuple(MODE_LABEL)),
        ),
        returns="the live position",
    ),
)


class IssueSelectorModel(BoardModel):
    """Labeled issues, the live output, and the claims that keep a ticket from leaving twice."""

    node_name = NODE
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS
    inputs = INPUTS

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self._label = self._parameters.get(PARAM_ISSUE_LABEL, "").strip() or DEFAULT_LABEL
        self._labels: list[str] = []
        self._labels_for = ""
        self._mode = saved_mode(self._parameters.get(PARAM_MUX, ""))
        self._target = ""
        self._rows: dict[int, IssueTicket] = {}
        # Orders this model sent. A WORK hash nobody has picked up yet is only
        # known to be live while this model remembers sending it, and only for
        # SESSION_CLAIM_TTL_SEC.
        self._sessions = SessionOrders(SESSION_CLAIM_TTL_SEC)
        # True while the status line is the mode explanation, so a cable
        # change can rewrite it. A dispatch or a poll result is not rewritten.
        self._status_resting = True
        self._cable_signature = self._signature()
        self._status = self._resting_line()
        self._status_color = tuple(MUTED)
        self._sync_parameters()

    # --- older names ------------------------------------------------------------

    @property
    def _session_orders(self) -> dict[str, float]:
        """Order id -> ``time.monotonic()`` at send (the ``SessionOrders`` map)."""
        return self._sessions.sent

    @_session_orders.setter
    def _session_orders(self, value: Mapping[str, float]) -> None:
        self._sessions.sent = dict(value)

    def _live_session_orders(self) -> set[str]:
        """Order ids still inside the claim window. Older ones are forgotten."""
        return self._sessions.live()

    def _remember_orders(self, order_ids: Any) -> None:
        self._sessions.remember(order_ids)

    # --- state ------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        out = self.board_state()
        out.update(
            {
                "label": self._label,
                "labels": self._label_items(),
                "mode": self._mode,
                "target": self._target,
                "resting": self._status_resting,
                "lamp_tip": self._lamp_tip(),
                "mux_tip": f"{self._resting_line()} · click switches",
                "rows": [
                    {**asdict(ticket), "key": ticket.id, "label": ticket.name, "tip": ticket_tip(ticket)}
                    for ticket in self._rows.values()
                ],
                "sent": sent_ages(self._sessions.sent, time.monotonic()),
            }
        )
        return out

    def restore(self, state: Mapping[str, Any]) -> None:
        """Take back the rows (for the same repo), the repo's labels, and the session claims."""
        self._sessions.sent.update(
            sent_from_ages(state.get("sent"), time.monotonic(), SESSION_CLAIM_TTL_SEC)
        )
        labels = state.get("labels")
        if isinstance(labels, list):
            self._labels = [str(name) for name in labels if str(name).strip()]
        repo = str(state.get("repo") or "").strip()
        rows = state.get("rows")
        if repo and isinstance(rows, list):
            self._current_repo_url = repo
            for raw in rows:
                if not isinstance(raw, Mapping):
                    continue
                number = row_id(raw.get("id"))
                if number is None:
                    continue
                self._rows[number] = IssueTicket(
                    id=number,
                    name=str(raw.get("name") or ""),
                    body=str(raw.get("body") or ""),
                    url=str(raw.get("url") or ""),
                    failed=bool(raw.get("failed")),
                    reason=str(raw.get("reason") or ""),
                )
            self._follow()

    # --- parameters ---------------------------------------------------------------

    def _sync_parameters(self) -> None:
        self._parameters[PARAM_ISSUE_LABEL] = self._label
        self._parameters[PARAM_MAX_DEPTH] = str(self._max_depth)
        self._parameters[PARAM_MUX] = self._mode

    def on_parameters(self, changed: Mapping[str, str]) -> None:
        super().on_parameters(changed)
        if PARAM_ISSUE_LABEL in changed:
            self.change_target_label(changed[PARAM_ISSUE_LABEL])
        if PARAM_MUX in changed:
            self.set_mode(changed[PARAM_MUX])
        self._sync_parameters()

    # --- pins ---------------------------------------------------------------------

    def pin_live(self, pin: str, role: str) -> bool:
        """Only the live ring position takes a cable; the other two are parked."""
        if role == "out" and pin in MODE_LABEL:
            return pin == self._mode
        return super().pin_live(pin, role)

    def on_value(self, pin: str, value: Any) -> None:
        if pin == "repo":
            self._follow_repo(_repo_url_from_cable(value))
            self._follow()
        elif pin == "target":
            self._target = _target_from_cable(value)
            self._follow()
            self.changed()

    # --- the mode and the status line ----------------------------------------------

    def _signature(self) -> tuple[str, bool, str]:
        return (self._mode, bool(self._current_repo_url), self._target)

    def _follow(self) -> None:
        """Restate the mode when the ring moves, or when the line is still the mode explanation."""
        signature = self._signature()
        if signature == self._cable_signature:
            return
        previous, self._cable_signature = self._cable_signature, signature
        mode_changed = previous is None or previous[0] != signature[0]
        if mode_changed or self._status_resting:
            self._set_status(self._resting_line(), MUTED)

    def _mode_label(self) -> str:
        return MODE_LABEL[self._mode]

    def _resting_line(self) -> str:
        """The mode, and the input a row press still needs."""
        label = self._mode_label()
        if not self._current_repo_url:
            return f"{label} mode · needs REPO"
        if self._mode == "work_order":
            if self._target:
                return f"{label} mode · {self._target}"
            return f"{label} mode · factory picks the branch"
        return f"{label} mode"

    def _present(self, text: str) -> str:
        """Put the live mode on a status line that does not name one yet."""
        if text in ("Idle", "No Git connection"):
            return self._resting_line()
        head = f"{self._mode_label()} mode"
        if text.startswith(head):
            return text
        return f"{head} · {text}"

    def _set_status(self, text: str, color: Any, *_extra: Any) -> None:
        shown = self._present(str(text))
        self._status_resting = shown == self._resting_line()
        self._log_status(shown, color)
        super()._set_status(shown, color)

    def _lamp_tip(self) -> str:
        """The lamp legend. A poll or a dispatch adds what it said."""
        if self._status_resting or not self._status:
            return CONNECTION_LAMP_TIP
        return f"{CONNECTION_LAMP_TIP} · {self._status}"

    def _phase_for(self, text: str, color: Any) -> str:
        """What a fetch result means for the connection lamp."""
        if text == "No Git connection":
            return CONN_OFF
        if tuple(color) == tuple(STATUS_OK):
            return CONN_CONNECTED
        if tuple(color) == tuple(STATUS_FAIL):
            return CONN_ERROR
        return self._conn_phase

    def _label_items(self) -> list[str]:
        items = list(self._labels)
        if self._label not in items:
            items.insert(0, self._label)
        return items

    def set_mode(self, mode: str) -> str:
        """View input: the ring stepped. The canvas has already cut that position's cables."""
        self._mode = saved_mode(mode)
        self._sync_parameters()
        self._follow()
        self.changed()
        return self._mode

    # --- the board ------------------------------------------------------------------

    def _clear_rows(self) -> None:
        self._rows.clear()
        self.changed()

    def _clear_board(self) -> None:
        self._rows.clear()
        self._conn_phase = CONN_OFF
        self._set_status(self._resting_line(), MUTED)

    def _set_labels(self, labels: Any) -> None:
        self._labels = [str(name) for name in (labels or ()) if str(name).strip()]
        self.changed()

    def _sync_tickets(self, issues: Any) -> None:
        """Replace the board with the latest set; drop anything else.

        The set arrives already filtered: tickets Redis says are taken never
        reach it, and a ticket whose run failed comes back marked, which is
        the retry. MAX_DEPTH caps the well, not this list. Overflow scrolls.
        """
        visible = list(issues or ())
        live = {issue.id for issue in visible}
        for ticket_id in list(self._rows):
            if ticket_id not in live:
                del self._rows[ticket_id]
        for issue in visible:
            self._rows[issue.id] = issue
        self.changed()

    # --- actions --------------------------------------------------------------------

    def list_tickets(self) -> list[dict[str, str]]:
        """LIST_TICKETS. Tickets on the board. ``id`` is what SEND_TICKETS takes."""
        return [
            {
                "id": str(ticket.id),
                "title": ticket.name,
                "url": ticket.url,
                "failed": "1" if ticket.failed else "",
                "reason": ticket.reason,
            }
            for ticket in self._rows.values()
        ]

    def send_tickets(self, ticket_id: object) -> bool:
        """SEND_TICKETS. Act on one id from LIST_TICKETS, the way the row button does."""
        issue_id = row_id(ticket_id)
        if issue_id is None or issue_id not in self._rows:
            return False
        return self._press(issue_id)

    def change_target_label(self, label: str) -> bool:
        """CHANGE_TARGET_LABEL. Clears the board; the next poll fetches that queue."""
        chosen = str(label or "").strip() or DEFAULT_LABEL
        self._label = chosen
        self._sync_parameters()
        self._rows.clear()
        self._set_status(self._resting_line(), MUTED)
        return self._label == chosen

    # --- the poll ----------------------------------------------------------------------

    def _poll_snapshot(self) -> tuple:
        return (
            self._current_repo_url,
            self._label,
            self._redis,
            self._sessions.live(),
            self._labels_for,
            self.ctx.redis_url,
        )

    def _fetch(self, snapshot: tuple) -> list[tuple]:
        """Worker: check the repo, its labels (once per repo), the labeled issues, the claims."""
        url, label, client, sent, labels_for, redis_url = snapshot
        if not url:
            return [("status", "No Git connection", MUTED, "")]
        parsed = parse_github_repo(url)
        if not parsed:
            return [("status", "Unsupported URL (GitHub https or SSH required)", STATUS_FAIL, url)]
        owner, repo = parsed
        repo_url = normalize_repo_url(url, owner, repo)
        ok, err = self.io_name("check_repo")(owner, repo)
        if not ok:
            return [("status", err or "Connection failed", STATUS_FAIL, url)]
        messages: list[tuple] = []
        slug = f"{owner}/{repo}"
        if labels_for != slug:
            got, labels, _err = self.io_name("list_repo_labels")(owner, repo)
            if got:
                messages.append(("labels", list(labels), url, slug))
        client, handed = self._with_client(client, redis_url)
        messages.extend(handed)
        ok, tickets, err, client_failed = labeled_tickets(
            self.io_name, owner, repo, label, client, sent
        )
        if client_failed:
            messages.append(("client", None))
        if not ok:
            return messages + [("status", err or "Connection failed", STATUS_FAIL, url)]
        failed = sum(1 for ticket in tickets if ticket.failed)
        note = f"Connected — {len(tickets) - failed} {label} issue(s)"
        if failed:
            note = f"{note}, {failed} failed"
        for ticket in tickets:
            ticket.url = repo_url
        return messages + [("status", note, STATUS_OK, url), ("sync", tickets, url)]

    def _fetch_labeled(
        self,
        owner: str,
        repo: str,
        label: str,
        fetched_for: Optional[str] = None,
    ) -> tuple[bool, list[IssueTicket], Optional[str]]:
        """The repo check, then the labeled issues no one holds, on the calling thread."""
        _ = fetched_for
        ok, err = self.io_name("check_repo")(owner, repo)
        if not ok:
            return False, [], err
        ok, tickets, err, client_failed = labeled_tickets(
            self.io_name, owner, repo, label, self._client(), self._live_session_orders()
        )
        if client_failed:
            self._redis = None
        return ok, tickets, err

    def _apply(self, message: tuple) -> None:
        super()._apply(message)
        kind = message[0] if message else ""
        if kind == "status":
            fetched_for = message[3] if len(message) > 3 else None
            if self._accepts_repo(fetched_for):
                self._conn_phase = self._phase_for(message[1], message[2])
                self._set_status(message[1], message[2])
        elif kind == "labels":
            fetched_for = message[2] if len(message) > 2 else None
            if self._accepts_repo(fetched_for):
                self._set_labels(message[1])
                if len(message) > 3:
                    self._labels_for = str(message[3])
        elif kind == "sync":
            fetched_for = message[2] if len(message) > 2 else None
            if self._accepts_repo(fetched_for):
                self._sync_tickets(message[1])

    # --- a press -------------------------------------------------------------------------

    def _press(self, issue_id: int) -> bool:
        """One row press in the live mode. True when that output left."""
        ticket = self._rows.get(issue_id)
        if ticket is None:
            return False
        if not (self._current_repo_url or ticket.url or "").strip():
            self._set_status(self._resting_line(), STATUS_WARN)
            return False
        if self._mode == "command":
            landed = self._broadcast_command(ticket)
        elif self._mode == "target":
            landed = self._broadcast_target(ticket)
        else:
            landed = self._dispatch_work(ticket, issue_id)
        # After the mode's output: a downstream stage then already holds the
        # order, or receives it inside the window a WHEN opens.
        if landed:
            self.emit_when("when")
        return landed

    def _broadcast_command(self, ticket: IssueTicket) -> bool:
        """COMMAND mode. The issue text leaves on the command pin. No claim."""
        text = issue_command(ticket).strip()
        title = (ticket.name or "").strip()
        payload: dict[str, str] = {"issue": str(ticket.id)}
        if text:
            payload["instructions"] = text
        if title:
            payload["title"] = title
        self.emit_value("command", payload)
        self._set_status(f"sent #{ticket.id}", STATUS_OK)
        return True

    def _broadcast_target(self, ticket: IssueTicket) -> bool:
        """TARGET mode. The issue reference leaves on the target pin. No claim."""
        self.emit_value("target", {"issue": str(ticket.id)})
        self._set_status(f"sent #{ticket.id}", STATUS_OK)
        return True

    def _dispatch_work(self, ticket: IssueTicket, issue_id: int) -> bool:
        repo_url = (self._current_repo_url or ticket.url or "").strip()
        parsed = parse_github_repo(repo_url)
        if parsed:
            owner, repo = parsed
            repo_url = normalize_repo_url(repo_url, owner, repo)
        contract: dict[str, Any] = {
            "repo_url": repo_url,
            "title": ticket.name,
            "instructions": ticket.body or ticket.name,
            "auto_pr": True,
            "pictures": extract_issue_pictures(ticket.body),
            "issue": str(issue_id),
        }
        # A missing or blank TARGET is not filled from the repository's default
        # branch. The work hash then omits ``ref``; the factory chooses the base.
        if self._target:
            contract["ref"] = self._target
        member = self.ctx.member_id
        try:
            order_ids = self._dispatch("work_order", contract)
            self._remember_orders(order_ids)
        except WorkUndelivered as exc:
            # Orders that did reach a listener still hold the ticket.
            self._remember_orders(exc.delivered)
            message = f"Not delivered #{issue_id}: {exc}"
            log_fe_error(NODE, message, exc, instance=member)
            self._set_status(message, STATUS_FAIL)
            if exc.delivered:
                self._rows.pop(issue_id, None)
                self.changed()
                return True
            return False
        except WorkUnrouted:
            self._set_status("no WORK_ORDER input", STATUS_FAIL)
            return False
        except ValueError as exc:
            self._set_status(f"Cannot dispatch #{issue_id}: {exc}", STATUS_FAIL)
            return False
        except redis.RedisError as exc:
            self._set_status(f"Redis publish failed: {exc}", STATUS_FAIL)
            return False
        self._rows.pop(issue_id, None)
        self._set_status(f"Dispatched #{issue_id} → {len(order_ids)} WORK", STATUS_PENDING)
        return True
