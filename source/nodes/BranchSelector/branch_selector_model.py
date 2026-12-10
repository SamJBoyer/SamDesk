"""Branch Selector model: the repo's branches, the PR / Green / Red filters, TARGET then WHEN.

A graph runner hosts it headless; until the canvas is a viewer the canvas hosts
the same class (``samdesk_ui.hosted_model``) and ``branch_selector_app`` is its
view. ``source/contracts/redis/runner.md`` ("Node model", "Boards") is the
contract; ``samdesk_contracts.runner.board.BoardModel`` is the shared half.

PR off lists every branch. PR on lists branches with an open pull. Green keeps
the mergeable ones, Red the conflicting ones, and a pull GitHub has not scored
shows only when neither of those is checked. A row can be highlighted
(``highlight_ticket``); the highlighted branch is on TARGET whenever the
highlight changes, and at start if one is held, with no WHEN. A press
highlights that row, writes its name on TARGET, then fires WHEN once. A poll reads branches and open pulls on a
worker, each conditional on its ETag; a 304 or a rate limit keeps the list.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from samdesk_contracts import load_parameter_names
from samdesk_contracts.chrome import MUTED, STATUS_FAIL, STATUS_OK, STATUS_PENDING
from samdesk_contracts.human_gate import (  # noqa: F401 - the list readers are io names
    list_branches,
    list_open_prs,
    parse_github_repo,
)
from samdesk_contracts.node_logging import log_fe_error
from samdesk_contracts.runner.board import (
    CONN_CONNECTED,
    CONN_CONNECTING,
    CONN_ERROR,
    BoardModel,
    depth_input,
    plural,
)
from samdesk_contracts.runner.model import ModelContext

from branch_selector_actions import ACTIONS, PINS

NODE = "BranchSelector"
PARAM_PR = "PR"
PARAM_GREEN = "GREEN"
PARAM_RED = "RED"
PARAM_MAX_DEPTH = "MAX_DEPTH"
# The lamp before a poll connects. Red, like "off" on the other boards.
CONN_DOWN = "down"


def _flag(value: object) -> bool:
    """A checkbox parameter. ``1`` / ``true`` / ``yes`` / ``on``, or a real bool."""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class BranchRow:
    """One branch on the board. ``pr`` is None when the branch has no open pull."""

    branch: str
    pr: Optional[int] = None
    mergeable: Optional[bool] = None

    @property
    def token(self) -> str:
        """A tag-safe id. The branch name itself can contain ``/``."""
        slug = re.sub(r"[^A-Za-z0-9]+", "_", self.branch).strip("_").lower() or "branch"
        digest = hashlib.sha1(self.branch.encode("utf-8")).hexdigest()[:8]
        return f"{slug[:24]}_{digest}"


def _selected(
    branches: list[str],
    pulls: Mapping[str, tuple[int, Optional[bool]]],
    *,
    pr: bool,
    green: bool,
    red: bool,
) -> list[BranchRow]:
    """Rows for these boxes.

    ``pulls`` maps a head branch to ``(number, mergeable)``. ``mergeable`` is
    True, False, or None while GitHub is still scoring. With PR off, Green and
    Red are ignored. With PR on and neither of them checked, every open pull
    is shown, including the unscored ones. With either checked, an unscored
    pull stays off.
    """
    ordered: list[str] = []
    seen: set[str] = set()
    for name in list(branches) + list(pulls):
        text = str(name or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        ordered.append(text)
    rows: list[BranchRow] = []
    for name in ordered:
        pull = pulls.get(name)
        if not pr:
            if pull is None:
                rows.append(BranchRow(name))
            else:
                number, mergeable = pull
                rows.append(BranchRow(name, number, mergeable))
            continue
        if pull is None:
            continue
        number, mergeable = pull
        if not green and not red:
            rows.append(BranchRow(name, number, mergeable))
            continue
        if mergeable is True and green:
            rows.append(BranchRow(name, number, True))
        elif mergeable is False and red:
            rows.append(BranchRow(name, number, False))
    return rows


def _read_result(result: object) -> tuple[bool, object, str, bool, bool, str]:
    """``(ok, payload, error, rate_limited, not_modified, etag)``."""
    seq = result if isinstance(result, tuple) else ()
    ok = bool(seq[0]) if seq else False
    payload = seq[1] if len(seq) > 1 else None
    err = str(seq[2]) if len(seq) > 2 and seq[2] else ""
    limited = bool(getattr(result, "rate_limited", False)) or "rate limit" in err.lower()
    return (
        ok,
        payload,
        err,
        limited,
        bool(getattr(result, "not_modified", False)),
        str(getattr(result, "etag", "") or ""),
    )


def lamp_tone(row: BranchRow) -> str:
    """The row lamp: muted with no pull, then mergeable, conflicting, or still scoring."""
    if row.pr is None:
        return "muted"
    if row.mergeable is True:
        return "success"
    if row.mergeable is False:
        return "failure"
    return "pending"


def lamp_tip(row: BranchRow) -> str:
    if row.pr is None:
        return "no pull request"
    if row.mergeable is True:
        return f"#{row.pr} mergeable"
    if row.mergeable is False:
        return f"#{row.pr} conflicts"
    return f"#{row.pr} mergeability unknown"


def row_face(row: BranchRow) -> str:
    if row.pr is None:
        return row.branch
    return f"#{row.pr}  {row.branch}"


def row_tip(row: BranchRow) -> str:
    if row.pr is None:
        return f"{row.branch}\nno pull request"
    return f"{row.branch}\n{lamp_tip(row)}"


INPUTS = (depth_input("branch_selector_model"),)


class BranchSelectorModel(BoardModel):
    """Branches and open pulls on the cabled repo, filtered; a press broadcasts one."""

    node_name = NODE
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS
    inputs = INPUTS

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self._pr = _flag(self._parameters.get(PARAM_PR, ""))
        self._green = _flag(self._parameters.get(PARAM_GREEN, ""))
        self._red = _flag(self._parameters.get(PARAM_RED, ""))
        self._branches: list[str] = []
        self._pulls: dict[str, tuple[int, Optional[bool]]] = {}
        self._branch_etag = ""
        self._branch_etag_url = ""
        self._pr_etag = ""
        self._pr_etag_url = ""
        self._connected = False
        self._conn_phase = CONN_DOWN
        self._status = "Idle"
        # The highlighted branch. It is the TARGET, with no WHEN.
        self._highlight = ""
        self._sync_parameters()

    # --- state ------------------------------------------------------------------

    def state(self) -> dict[str, Any]:
        self._sync_parameters()
        out = self.board_state()
        out.update(
            {
                "pr": self._pr,
                "green": self._green,
                "red": self._red,
                "connected": self._connected,
                "highlight": self._highlight,
                "branches": list(self._branches),
                "pulls": {name: [number, merge] for name, (number, merge) in self._pulls.items()},
                "rows": [
                    {
                        "key": row.token,
                        "branch": row.branch,
                        "pr": row.pr,
                        "mergeable": row.mergeable,
                        "label": ("> " if row.branch == self._highlight else "") + row_face(row),
                        "tip": row_tip(row),
                        "lamp": lamp_tone(row),
                        "lamp_tip": lamp_tip(row),
                        "highlighted": row.branch == self._highlight,
                    }
                    for row in self._visible()
                ],
            }
        )
        return out

    def restore(self, state: Mapping[str, Any]) -> None:
        """Take back the branch list and pulls for the same repo; the lamp is polled afresh."""
        repo = str(state.get("repo") or "").strip()
        branches = state.get("branches")
        pulls = state.get("pulls")
        if not repo or not isinstance(branches, list):
            return
        self._highlight = str(state.get("highlight") or "").strip()
        self._current_repo_url = repo
        self._branches = [str(name) for name in branches if str(name).strip()]
        if isinstance(pulls, Mapping):
            for name, value in pulls.items():
                if isinstance(value, (list, tuple)) and len(value) == 2:
                    try:
                        number = int(value[0])
                    except (TypeError, ValueError):
                        continue
                    merge = value[1] if value[1] is True or value[1] is False else None
                    self._pulls[str(name)] = (number, merge)

    def start(self) -> None:
        super().start()
        if self._highlight and self._on_board(self._highlight):
            self.emit_value("target", self._highlight)

    def _sync_parameters(self) -> None:
        self._parameters[PARAM_PR] = "1" if self._pr else "0"
        self._parameters[PARAM_GREEN] = "1" if self._green else "0"
        self._parameters[PARAM_RED] = "1" if self._red else "0"
        self._parameters[PARAM_MAX_DEPTH] = str(self._max_depth)

    def parameters(self) -> dict[str, str]:
        self._sync_parameters()
        return super().parameters()

    def on_parameters(self, changed: Mapping[str, str]) -> None:
        super().on_parameters(changed)
        if PARAM_PR in changed:
            self._pr = _flag(changed[PARAM_PR])
        if PARAM_GREEN in changed:
            self._green = _flag(changed[PARAM_GREEN])
        if PARAM_RED in changed:
            self._red = _flag(changed[PARAM_RED])
        self._on_filter()

    # --- the filters ---------------------------------------------------------------

    def _visible(self) -> list[BranchRow]:
        return _selected(
            list(self._branches), dict(self._pulls), pr=self._pr, green=self._green, red=self._red
        )

    def _set_status(self, text: str, color: Any, *_extra: Any) -> None:
        self._log_status(str(text), color)
        super()._set_status(text, color)

    def _connected_line(self) -> str:
        return f"Connected — {plural(len(self._visible()), 'branch')}"

    def _on_filter(self) -> None:
        self._sync_parameters()
        self.changed()
        if self._connected:
            self._set_status(self._connected_line(), STATUS_OK)

    def set_pr_box(self, value: object) -> bool:
        """SET_PR_BOX. Green and Red follow: disabled while this is off."""
        self._pr = _flag(value)
        self._on_filter()
        return True

    def set_green_box(self, value: object) -> bool:
        """SET_GREEN_BOX. False while PR is off; the stored check stays."""
        if not self._pr:
            return False
        self._green = _flag(value)
        self._on_filter()
        return True

    def set_red_box(self, value: object) -> bool:
        """SET_RED_BOX. False while PR is off; the stored check stays."""
        if not self._pr:
            return False
        self._red = _flag(value)
        self._on_filter()
        return True

    def list_tickets(self) -> list[dict[str, object]]:
        """LIST_TICKETS. Branches on the board. ``id`` is the branch name."""
        return [
            {"id": row.branch, "branch": row.branch, "pr": row.pr, "mergeable": row.mergeable}
            for row in self._visible()
        ]

    def send_tickets(self, ticket_id: object) -> bool:
        """SEND_TICKETS. Broadcast one branch on TARGET, then fire WHEN."""
        wanted = str(ticket_id or "").strip()
        if not wanted or not self._on_board(wanted):
            return False
        self._highlight = wanted
        self.emit_value("target", wanted)
        self.emit_when("when")
        self.changed()
        return True

    def highlight_ticket(self, ticket_id: object) -> bool:
        """HIGHLIGHT_TICKET. Put that branch on TARGET without firing WHEN."""
        wanted = str(ticket_id or "").strip()
        if not wanted or not self._on_board(wanted):
            return False
        if wanted != self._highlight:
            self._highlight = wanted
            self.changed()
        self.emit_value("target", wanted)
        return True

    def _on_board(self, branch: str) -> bool:
        return any(row.branch == branch for row in self._visible())

    # --- the board ------------------------------------------------------------------

    def _clear_rows(self) -> None:
        self._branches = []
        self._pulls = {}
        self.changed()

    def _clear_board(self) -> None:
        self._branches = []
        self._pulls = {}
        self._branch_etag = ""
        self._branch_etag_url = ""
        self._pr_etag = ""
        self._pr_etag_url = ""
        self._connected = False
        self._conn_phase = CONN_DOWN
        self._set_status("Idle" if self._current_repo_url else "No Git connection", MUTED)

    def _connecting_phase(self) -> str:
        return CONN_CONNECTING if self._current_repo_url else CONN_DOWN

    # --- the poll ---------------------------------------------------------------------

    def _poll_snapshot(self) -> tuple:
        url = self._current_repo_url
        return (
            url,
            self._branch_etag if self._branch_etag_url == url else "",
            self._pr_etag if self._pr_etag_url == url else "",
            list(self._branches),
            dict(self._pulls),
        )

    def _fetch(self, snapshot: tuple) -> list[tuple]:
        """Worker: branches, then open pulls (with mergeability), each on its ETag."""
        url, branch_etag, pr_etag, branches, pulls = snapshot
        if not url:
            return [("down", url)]
        parsed = parse_github_repo(url)
        if not parsed:
            return [("status", "Unsupported URL", STATUS_FAIL, url)]
        owner, repo = parsed

        branch_result = self.io_name("list_branches")(owner, repo, if_none_match=branch_etag)
        b_ok, b_payload, b_err, b_limited, b_fresh, b_etag = _read_result(branch_result)
        if b_limited or not (b_ok or b_fresh):
            return self._fail(url, b_limited, b_err or "Failed to list branches")

        pr_result = self.io_name("list_open_prs")(
            owner, repo, if_none_match=pr_etag, resolve_mergeable=True
        )
        p_ok, p_payload, p_err, p_limited, p_fresh, p_etag = _read_result(pr_result)
        if p_limited or not (p_ok or p_fresh):
            return self._fail(url, p_limited, p_err or "Failed to list pull requests")

        if not b_fresh:
            if not isinstance(b_payload, list):
                return self._fail(url, False, "Failed to list branches")
            branches = [str(name).strip() for name in b_payload if str(name).strip()]
        if not p_fresh:
            if not isinstance(p_payload, list):
                return self._fail(url, False, p_err or "Failed to list pull requests")
            pulls = {}
            for pr in p_payload:
                branch = str(getattr(pr, "branch", "") or "").strip()
                if not branch or branch in pulls:
                    continue
                flag = getattr(pr, "mergeable", None)
                mergeable = flag if flag is True or flag is False else None
                try:
                    number = int(pr.number)
                except (TypeError, ValueError, AttributeError):
                    continue
                pulls[branch] = (number, mergeable)
        return [("data", url, branches, pulls, b_etag, p_etag), ("ready", url)]

    def _fail(self, url: str, limited: bool, err: str) -> list[tuple]:
        if limited:
            log_fe_error(NODE, "Rate limit exceeded", instance=self.ctx.member_id)
            return [("status", "Rate limit exceeded", STATUS_FAIL, url)]
        return [("status", err or "Connection failed", STATUS_FAIL, url)]

    def _apply(self, message: tuple) -> None:
        super()._apply(message)
        kind = message[0] if message else ""
        if kind == "data":
            _kind, url, branches, pulls, b_etag, p_etag = message
            if url != self._current_repo_url:
                return
            self._branches = list(branches)
            self._pulls = dict(pulls)
            if b_etag:
                self._branch_etag, self._branch_etag_url = b_etag, url
            if p_etag:
                self._pr_etag, self._pr_etag_url = p_etag, url
            self.changed()
            return
        if kind not in ("ready", "down", "status"):
            return
        fetched = message[1] if kind in ("ready", "down") else (message[3] if len(message) > 3 else None)
        if not self._accepts_repo(fetched):
            return
        if kind == "ready":
            self._connected = True
            self._conn_phase = CONN_CONNECTED
            self._on_filter()
        elif kind == "down":
            self._connected = False
            self._conn_phase = CONN_DOWN
            self._set_status("No Git connection", MUTED)
        else:
            self._connected = False
            self._conn_phase = CONN_ERROR
            self._set_status(message[1], message[2])


# Row lamp colors by tone, for views; the model publishes the tone.
LAMP_COLORS = {
    "muted": MUTED,
    "success": STATUS_OK,
    "failure": STATUS_FAIL,
    "pending": STATUS_PENDING,
}
