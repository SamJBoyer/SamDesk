"""Merge Resolver model: the pulls that stopped merging, their fixes in hand, with no display.

A graph runner hosts it headless; until the canvas is a viewer the canvas hosts
the same class (``samdesk_ui.hosted_model``) and ``merge_resolver_app`` is its
view. ``source/contracts/redis/runner.md`` ("Node model", "Boards") is the
contract; ``samdesk_contracts.runner.board.BoardModel`` is the shared half.

Every open PR GitHub marks ``mergeable: false`` gets a row. Pressing one orders
a factory to fix that PR *on its own branch* (the work hash's ``ref``, plus
``fixes_pr``). The ticket leaves once the dispatch lands. Each poll rebuilds
what is in hand from the claims in Redis (``samdesk_contracts.wire.claims``),
so a later poll, a restart, or a re-cable cannot dispatch it twice. A fix whose
agent failed puts the ticket back, with the reason in its tooltip. A null
``mergeable`` is GitHub still calculating, so a sent pull stays off the board
until the score lands.

The pulls are the ones that target the cabled TARGET branch. With no branch
on that cable the board lists every base. It does not assume ``dev``.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Mapping, Optional

import redis
from samdesk_contracts import load_parameter_names
from samdesk_contracts.chrome import (
    CONNECTION_LAMP_TIP,
    MUTED,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_PENDING,
)
from samdesk_contracts.human_gate import (  # noqa: F401 - check_repo and list_merge_prs are io names
    MERGE_CHECK_FAILURE,
    check_repo,
    list_merge_prs,
    normalize_repo_url,
    parse_github_repo,
)
from samdesk_contracts.node_logging import clear_fe_error, log_fe_error
from samdesk_contracts.runner.board import (
    CONN_CONNECTED,
    CONN_ERROR,
    CONN_OFF,
    BoardModel,
    depth_input,
    plural,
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
from samdesk_contracts.wire.work import FIXES_PR_FIELD, WorkUndelivered, WorkUnrouted

from merge_resolver_actions import ACTIONS, PINS

NODE = "MergeResolver"
PARAM_MAX_DEPTH = "MAX_DEPTH"

COLOR_LIVE = STATUS_OK
COLOR_CONFLICT = STATUS_FAIL
COLOR_FIXING = STATUS_PENDING
COLOR_DIM = MUTED

_ISSUE_HASH = re.compile(r"^#(\d+)$")
_ISSUE_URL = re.compile(
    r"^https?://[^/\s]+/.+/issues/(\d+)(?:[/?#].*)?$",
    re.IGNORECASE,
)
# A queued poll that did not record which base it used (fixtures, previews).
_BASE_UNSET = object()


def _target_text(seated: object) -> str:
    """Branch name, or ``#N`` when the TARGET dict names an issue."""
    if isinstance(seated, Mapping):
        ref = str(seated.get("ref") or "").strip()
        if ref:
            return ref
        issue = str(seated.get("issue") or "").strip().lstrip("#")
        return f"#{issue}" if issue else ""
    return str(seated or "").strip()


def _branch_base(raw: str | None) -> tuple[str, str]:
    """Return ``(branch, note)`` for a TARGET cable.

    ``branch`` is the ``base`` passed to ``list_merge_prs``. Empty lists every
    base: this board does not assume ``dev``, and it does not substitute the
    repository's default branch. An issue reference (``#N`` or an issue URL)
    is not a branch. ``note`` says so, and the list stays every base.
    """
    text = str(raw or "").strip()
    if not text:
        return "", ""
    if _ISSUE_HASH.match(text) or _ISSUE_URL.match(text):
        return "", f"{text} is an issue, not a branch"
    return text, ""


FIX_INSTRUCTIONS = """Pull request #{pr} on branch `{branch}` no longer merges into `{base}`.
{url}

Work on `{branch}`: bring `{base}` into it and resolve every conflict so the \
pull request is mergeable again. Keep the branch's own changes intact and \
change nothing the conflict does not require. Run the tests the conflicting \
files touch before you push.

{detail}"""


@dataclass
class GateRow:
    id: int
    name: str
    url: str
    branch: str
    base: str


def fetch_rows(
    io: Any, owner: str, repo: str, list_base: str = ""
) -> tuple[bool, list[GateRow], Optional[str], list[int]]:
    """``(ok, rows, error, unscored)``: conflicting pulls into ``list_base`` (every base when empty)."""
    ok, err = io("check_repo")(owner, repo)
    if not ok:
        return False, [], err, []
    # Empty lists every base. A cabled branch is the only filter. Never dev.
    unscored: list[int] = []
    ok, prs, err = io("list_merge_prs")(
        owner,
        repo,
        MERGE_CHECK_FAILURE,
        unscored=unscored,
        base=list_base or None,
    )
    if not ok:
        return False, [], err, []
    rows = [
        GateRow(id=pr.number, name=pr.title, url=pr.url, branch=pr.branch, base=pr.base or list_base)
        for pr in prs
    ]
    return True, rows, None, unscored


def read_claims(
    io: Any, client: Any, owner: str, repo: str, sent: set[str], member: str
) -> tuple[Optional[dict[int, tuple[str, str]]], bool]:
    """``(claims, client_failed)``. ``None`` claims when Redis cannot be read; the board keeps its marks."""
    if client is None:
        return None, False
    try:
        return io("issue_claims")(client, owner, repo, sent, handoff_holds=False), False
    except (redis.RedisError, OSError) as exc:
        log_fe_error(NODE, f"Redis read failed: {exc}", exc, instance=member)
        return None, True


INPUTS = (depth_input("merge_resolver_model"),)


class MergeResolverModel(BoardModel):
    """Conflicting pulls, the fixes in hand, and the press that sends one to be fixed."""

    node_name = NODE
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS
    inputs = INPUTS

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        # The rows on the board (conflicting pulls not in hand).
        self._rows: dict[int, GateRow] = {}
        # PRs with a live fix order ("fixing"). Rebuilt from Redis claims on
        # every poll; a press adds to it until the next poll sees the order.
        self._stale: set[int] = set()
        # PRs whose newest fix failed: number -> reason ("run failed").
        self._failed: dict[int, str] = {}
        # Orders this model sent (bridge until a factory records them), and
        # when each PR was pressed, so a poll that started earlier cannot
        # re-arm a row pressed while it ran.
        self._sessions = SessionOrders()
        self._pressed: dict[int, float] = {}
        # Branch ``list_merge_prs`` filters on. Empty lists every base.
        self._list_base = ""
        self._target_note = ""
        self._target_synced = False
        self._status = "Idle"
        self._status_detail = ""
        self._sent_note = ""
        self._parameters[PARAM_MAX_DEPTH] = str(self._max_depth)

    # --- state ------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        out = self.board_state()
        out.update(
            {
                "list_base": self._list_base,
                "target_note": self._target_note,
                "base_face": self._list_base or "every base",
                "base_tip": self._base_phrase(),
                "detail": self._status_detail,
                "status_tip": self._status_tip(),
                "lamp_tip": self._lamp_tip(),
                "fixing": sorted(self._stale),
                "failed": {str(number): reason for number, reason in self._failed.items()},
                "rows": [
                    {
                        "key": row.id,
                        "id": row.id,
                        "name": row.name,
                        "url": row.url,
                        "branch": row.branch,
                        "base": row.base,
                        "state": self._row_state(row),
                        "label": self._row_label(row),
                        "tip": self._row_tip(row),
                        "enabled": self._row_state(row) == "conflict",
                    }
                    for row in self._rows.values()
                ],
                "sent": sent_ages(self._sessions.sent, time.monotonic()),
            }
        )
        return out

    def restore(self, state: Mapping[str, Any]) -> None:
        """Take back the session claims and the fixes in hand; rows come from the next poll."""
        self._sessions.sent.update(
            sent_from_ages(state.get("sent"), time.monotonic(), SESSION_CLAIM_TTL_SEC)
        )
        fixing = state.get("fixing")
        if isinstance(fixing, list):
            self._stale.update(n for n in (row_id(item) for item in fixing) if n is not None)
        repo = str(state.get("repo") or "").strip()
        if repo:
            self._current_repo_url = repo

    def on_parameters(self, changed: Mapping[str, str]) -> None:
        super().on_parameters(changed)
        self.changed()

    # --- inputs -------------------------------------------------------------------

    def on_value(self, pin: str, value: Any) -> None:
        if pin == "repo":
            if isinstance(value, Mapping):
                url = str(value.get("repo_url") or "").strip()
            else:
                url = str(value or "").strip()
            self._follow_repo(url)
        elif pin == "target":
            self._sync_target(value)

    def _sync_target(self, raw: object) -> None:
        """Follow the TARGET cable. A new branch clears rows; the next WHEN polls."""
        list_base, note = _branch_base(None if raw is None else _target_text(raw))
        first = not self._target_synced
        previous = self._list_base
        self._list_base = list_base
        self._target_note = note
        self._target_synced = True
        self.changed()
        if first or previous == list_base:
            return
        self._clear_board()

    def _base_phrase(self) -> str:
        """The base the lamp and the status tooltip name."""
        base = f"base {self._list_base}" if self._list_base else "every base"
        if self._target_note:
            return f"{self._target_note} · {base}"
        return base

    def _lamp_tip(self) -> str:
        legend = f"{CONNECTION_LAMP_TIP} · {self._base_phrase()}"
        status = (self._status or "").strip()
        if status and status not in ("Idle", "No Git connection"):
            return f"{legend} · {status}"
        return legend

    def _status_tip(self) -> str:
        if self._sent_note:
            return self._sent_note
        detail = self._status_detail or "conflicting PRs · agents fixing"
        phrase = self._base_phrase()
        if phrase not in detail:
            detail = f"{detail} · {phrase}"
        return detail

    def _merge_base(self, row: GateRow) -> str:
        """Branch the pull merges into. A cabled TARGET fills an empty one."""
        return row.base or self._list_base

    # --- status and the board ------------------------------------------------------

    def _set_status(self, text: str, color: Any, detail: str = "", *_extra: Any) -> None:
        self._status_detail = str(detail or "")
        self._sent_note = ""
        super()._set_status(text, color)

    def _clear_rows(self) -> None:
        self._rows.clear()
        self.changed()

    def _clear_board(self) -> None:
        self._rows.clear()
        self._stale.clear()
        self._failed.clear()
        if not self._current_repo_url or self._conn_phase == "connecting":
            # A base change drops the in-flight read. No cable is not a color.
            self._conn_phase = CONN_OFF
        if self._current_repo_url:
            self._set_status("Connected", COLOR_DIM, "reading the repo")
            return
        self._set_status("No Git connection", COLOR_DIM, "")

    def _sync_rows(
        self,
        rows: list[GateRow],
        unscored: Optional[list[int]] = None,
        claims: Optional[dict[int, tuple[str, str]]] = None,
        started: float = 0.0,
    ) -> None:
        conflict_ids = {row.id for row in rows}
        pending = set(unscored or ())
        if claims is not None:
            # Redis is the record. Keep only presses newer than this read.
            pressed = {rid for rid, at in self._pressed.items() if at >= started}
            self._pressed = {rid: at for rid, at in self._pressed.items() if rid in pressed}
            self._stale = {n for n, (state, _r) in claims.items() if state == CLAIMED} | pressed
            self._failed = {
                n: reason
                for n, (state, reason) in claims.items()
                if state == FAILED and n not in self._stale
            }
        # A null mergeable is GitHub rescoring, not a resolved conflict.
        # That pull stays in hand, and it stays off the board.
        self._stale &= conflict_ids | pending
        # A sent pull leaves once dispatched. It comes back only after that
        # claim ends and GitHub still calls it a conflict.
        shown = conflict_ids - self._stale
        for rid in list(self._rows):
            if rid not in shown:
                del self._rows[rid]
        for row in rows:
            if row.id in shown:
                self._rows[row.id] = row
        self._show_summary()

    def _show_summary(self) -> None:
        visible = len(self._rows)
        fixing = len(self._stale)
        blocked = sum(1 for row in self._rows.values() if not row.branch)
        if not visible and not fixing:
            if self._list_base:
                detail = f"every open PR into {self._list_base} merges"
            else:
                detail = "every open PR merges"
            self._set_status("Connected · all clear", COLOR_LIVE, detail)
            return
        parts = ["Connected"]
        if visible:
            parts.append(plural(visible, "conflict"))
        if fixing:
            parts.append(f"{fixing} fixing")
        waiting = visible - blocked
        # Blue when nothing left on the board can be sent and a fix is in hand.
        color = COLOR_FIXING if fixing and waiting == 0 else COLOR_CONFLICT
        detail = (
            f"{plural(waiting, 'PR')} waiting for an agent · "
            f"{fixing} being fixed · {blocked} without a head branch"
        )
        self._set_status(" · ".join(parts), color, detail)

    def _row_state(self, row: GateRow) -> str:
        if not row.branch:
            return "blocked"
        if row.id in self._stale:
            return "fixing"
        return "conflict"

    def _row_label(self, row: GateRow) -> str:
        """The branch is what the operator is deciding about, so lead with it."""
        if row.branch:
            return f"#{row.id} {row.branch}"
        return f"#{row.id} {row.name}"

    def _row_tip(self, row: GateRow) -> str:
        state = self._row_state(row)
        failed = self._failed.get(row.id, "")
        lead = {
            "conflict": (
                f"last fix: {failed} · press to send another agent"
                if failed
                else "conflicting · press to send an agent"
            ),
            "fixing": "an agent is fixing this",
            "blocked": "no head branch · an agent has nowhere to stand",
        }[state]
        lines = [f"#{row.id} {row.name}".strip()]
        shown = self._merge_base(row)
        if row.branch and shown:
            lines.append(f"{row.branch} → {shown}")
        elif row.branch:
            lines.append(row.branch)
        lines.append(lead)
        return "\n".join(lines)

    # --- actions --------------------------------------------------------------------

    def list_tickets(self) -> list[dict[str, str]]:
        """LIST_TICKETS. Conflicting pulls on the board. A pull whose fix is in hand is absent."""
        return [
            {
                "id": str(row.id),
                "title": row.name,
                "url": row.url,
                "branch": row.branch,
                "base": row.base,
                "fixing": "1" if row.id in self._stale else "",
            }
            for row in self._rows.values()
        ]

    def send_ticket(self, ticket_id: object) -> bool:
        """SEND_TICKET. Send one id from LIST_TICKETS, as the row button does."""
        issue_id = row_id(ticket_id)
        if issue_id is None or issue_id not in self._rows or issue_id in self._stale:
            return False
        self._press(issue_id)
        return issue_id in self._stale

    def poll_remote(self) -> None:
        """POLL_REMOTE. The cabled TARGET is the base; the lamp pulses blue until it lands."""
        self._target_synced = True
        super().poll_remote()

    # --- the poll ---------------------------------------------------------------------

    def _poll_snapshot(self) -> tuple:
        return (
            self._current_repo_url,
            self._list_base,
            self._redis,
            self._sessions.live(),
            self.ctx.redis_url,
            self.ctx.member_id,
        )

    def _fetch(self, snapshot: tuple) -> list[tuple]:
        """Worker: the repo check, the conflicting pulls, then the claims."""
        url, list_base, client, sent, redis_url, member = snapshot
        if not url:
            return [("conn", None, "", list_base), ("status", "No Git connection", COLOR_DIM, "", "", list_base)]
        parsed = parse_github_repo(url)
        if not parsed:
            log_fe_error(NODE, "Unsupported repo URL", instance=member)
            return [
                ("conn", False, url, list_base),
                ("status", "Unsupported repo URL", COLOR_CONFLICT, "GitHub https or SSH URL required", url, list_base),
            ]
        owner, repo = parsed
        started = time.monotonic()
        ok, rows, err, unscored = fetch_rows(self.io_name, owner, repo, list_base)
        if not ok:
            log_fe_error(NODE, err or "GitHub unreachable", instance=member)
            return [
                ("conn", False, url, list_base),
                ("status", "GitHub unreachable", COLOR_CONFLICT, err or "Connection failed", url, list_base),
            ]
        clear_fe_error(NODE, instance=member)
        client, messages = self._with_client(client, redis_url)
        claims, client_failed = read_claims(self.io_name, client, owner, repo, sent, member)
        if client_failed:
            messages.append(("client", None))
        return messages + [
            ("conn", True, url, list_base),
            ("sync", rows, unscored, url, claims, started, list_base),
        ]

    def _failure_messages(self, text: str, exc: BaseException, url: str) -> list[tuple]:
        base = self._list_base
        return [("conn", False, url, base), ("status", text, COLOR_CONFLICT, str(exc), url, base)]

    def _fetch_rows(
        self, owner: str, repo: str, list_base: str = ""
    ) -> tuple[bool, list[GateRow], Optional[str], list[int]]:
        """The conflicting pulls, on the calling thread."""
        return fetch_rows(self.io_name, owner, repo, list_base)

    def _read_claims(self, owner: str, repo: str) -> Optional[dict[int, tuple[str, str]]]:
        """Live and failed fix orders for this repo, on the calling thread; ``None`` when Redis is down."""
        claims, client_failed = read_claims(
            self.io_name, self._client(), owner, repo, self._sessions.live(), self.ctx.member_id
        )
        if client_failed:
            self._redis = None
        return claims

    def _accepts_result(self, fetched_for: object, fetched_base: object) -> bool:
        """Drop a poll for a repo or base this board is no longer reading."""
        if not self._accepts_repo(fetched_for):
            return False
        if fetched_base is _BASE_UNSET:
            return True
        return fetched_base == self._list_base

    def _apply(self, message: tuple) -> None:
        super()._apply(message)
        kind = message[0] if message else ""
        if kind == "conn":
            fetched_for = message[2] if len(message) > 2 else None
            fetched_base = message[3] if len(message) > 3 else _BASE_UNSET
            if not self._accepts_result(fetched_for, fetched_base):
                return
            if message[1] is None:
                self._conn_phase = CONN_OFF
            elif message[1]:
                self._conn_phase = CONN_CONNECTED
            else:
                self._conn_phase = CONN_ERROR
            self.changed()
        elif kind == "status":
            fetched_for = message[4] if len(message) > 4 else None
            fetched_base = message[5] if len(message) > 5 else _BASE_UNSET
            if not self._accepts_result(fetched_for, fetched_base):
                return
            detail = message[3] if len(message) > 3 else ""
            self._set_status(message[1], message[2], detail)
        elif kind == "sync":
            pending = message[2] if len(message) > 2 else None
            fetched_for = message[3] if len(message) > 3 else None
            claims = message[4] if len(message) > 4 else None
            started = message[5] if len(message) > 5 else 0.0
            fetched_base = message[6] if len(message) > 6 else _BASE_UNSET
            if not self._accepts_result(fetched_for, fetched_base):
                return
            self._sync_rows(message[1], pending, claims, started)

    # --- a press ---------------------------------------------------------------------

    def _mark_sent(self, issue_id: int, order_ids: Any) -> None:
        self._sessions.remember(order_ids)
        self._pressed[issue_id] = time.monotonic()
        self._failed.pop(issue_id, None)
        self._stale.add(issue_id)

    def _press(self, issue_id: int) -> None:
        """A row press: dispatch a fix of that pull on its own branch."""
        if issue_id in self._stale:
            return
        row = self._rows.get(issue_id)
        if row is None:
            return
        member = self.ctx.member_id
        branch = row.branch
        if not branch:
            log_fe_error(NODE, f"No PR branch on #{issue_id}", instance=member)
            self._set_status(f"No PR branch on #{issue_id}", COLOR_CONFLICT)
            return
        base = self._merge_base(row) or "the base it targets"
        url = self._current_repo_url
        parsed = parse_github_repo(url)
        if not parsed:
            log_fe_error(NODE, "Unsupported repo URL", instance=member)
            self._set_status("Unsupported repo URL", COLOR_CONFLICT, "GitHub https or SSH URL required")
            return
        owner, repo = parsed
        contract = {
            "repo_url": normalize_repo_url(url, owner, repo),
            "ref": branch,
            "title": f"merge-fix-pr-{row.id}",
            "instructions": FIX_INSTRUCTIONS.format(
                pr=row.id,
                branch=branch,
                base=base,
                url=row.url,
                detail=(row.name or "").strip(),
            ),
            "auto_pr": True,
            "issue": str(issue_id),
            # The order is a fix on this pull. A head named ``dev`` or ``main``
            # must not read as a new-pull order downstream.
            FIXES_PR_FIELD: str(issue_id),
        }
        try:
            order_ids = self._dispatch("work_order", contract)
        except WorkUndelivered as exc:
            log_fe_error(NODE, f"Not delivered #{issue_id}: {exc}", exc, instance=member)
            self._set_status(f"Not delivered #{issue_id}", COLOR_CONFLICT, str(exc))
            if exc.delivered:
                # Part of the dispatch landed: that fix is in hand.
                self._mark_sent(issue_id, exc.delivered)
                self._release_sent(issue_id)
            return
        except WorkUnrouted:
            log_fe_error(NODE, "no WORK_ORDER input", instance=member)
            self._set_status("no WORK_ORDER input", COLOR_CONFLICT, "cable work_order into Task Stage")
            return
        except ValueError as exc:
            log_fe_error(NODE, f"Cannot dispatch #{issue_id}: {exc}", exc, instance=member)
            self._set_status(f"Cannot dispatch #{issue_id}", COLOR_CONFLICT, str(exc))
            return
        except redis.RedisError as exc:
            log_fe_error(NODE, f"Redis publish failed: {exc}", exc, instance=member)
            self._set_status("Redis publish failed", COLOR_CONFLICT, str(exc))
            return
        self._mark_sent(issue_id, order_ids)
        self._release_sent(issue_id)
        self._sent_note = f"#{issue_id} sent to {plural(len(order_ids), 'WORK input')} on {branch}"
        self.changed()

    def _release_sent(self, issue_id: int) -> None:
        """The ticket leaves once sent. ``_stale`` keeps the next poll from seating it."""
        self._rows.pop(issue_id, None)
        self._show_summary()
