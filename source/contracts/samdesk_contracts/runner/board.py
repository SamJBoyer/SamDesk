"""The board model base: what Issue Selector, Branch Selector and Merge Resolver share.

Graph runners project (#492), wave 3 (#500). A board is a list of rows fetched
from the repo on the REPO cable. It is the same instrument three times:

- the REPO input names the repo. The first URL only records it; a later
  change (or a cut) clears the board. Nothing fetches until a poll.
- ``POLL_REMOTE`` (the WHEN input, an operator, an orchestrator) fetches once
  on a worker (``ctx.port.submit``). A poll asked for while one is in flight
  runs once more after it; there is no timer.
- the worker returns *messages*, applied back on the loop
  (:meth:`BoardModel._apply`). Each names the URL it was fetched for, so a
  result for a repo the board is no longer reading is dropped.
- ``MAX_DEPTH`` is the rows the view's well reserves (default 2, limit 20).

This module is the logic only. The view base is ``samdesk_ui.board.PollBoard``;
each node's model (``issue_selector_model`` and the rest) subclasses
:class:`BoardModel`. ``source/contracts/redis/runner.md`` ("Boards") is the
contract, including the double-hosting rule (:meth:`BoardModel.set_passive`).

Messages are tuples whose first item is the kind. Two kinds are the base's:
``("client", redis_client_or_None)`` hands the worker's Redis client back to
the model, and ``("status", text, color, ...)`` is each node's own. Status
colors are the ``samdesk_contracts.chrome`` tokens; :func:`tone_of` names them
for ``state()``.

I/O names (GitHub reads, the claims reader, ``redis_connect``) resolve
through :meth:`BoardModel.io_name`: first on ``model.io`` when a host set one,
then on the module that defines the model class. The canvas sets ``io`` to the
node's view module, so tests that patch a name there still intercept it.

Pure: no Dear PyGui, no samdesk package but contracts.
"""

from __future__ import annotations

import sys
from typing import Any, Iterable, Mapping, Optional

from samdesk_contracts.actions import ActionParam, NodeAction
from samdesk_contracts.chrome import (
    MUTED,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_PENDING,
    STATUS_WARN,
)
from samdesk_contracts.node_logging import clear_fe_error, log_fe_error
from samdesk_contracts.runner.model import ModelContext, NodeModel
from samdesk_contracts.supervisor_client import redis_connect  # noqa: F401 - an io_name default

PARAM_MAX_DEPTH = "MAX_DEPTH"
DEFAULT_DEPTH = 2
MAX_DEPTH_LIMIT = 20

# Connection lamp phases. Branch Selector calls "off" "down"; both read red.
CONN_OFF = "off"
CONN_CONNECTING = "connecting"
CONN_CONNECTED = "connected"
CONN_ERROR = "error"

TONE_SUCCESS = "success"
TONE_FAILURE = "failure"
TONE_PENDING = "pending"
TONE_WARNING = "warning"
TONE_MUTED = "muted"

_TONES = {
    tuple(STATUS_OK): TONE_SUCCESS,
    tuple(STATUS_FAIL): TONE_FAILURE,
    tuple(STATUS_PENDING): TONE_PENDING,
    tuple(STATUS_WARN): TONE_WARNING,
}

PASSIVE_NOTE = "view only · runner {graph} runs this board"


def tone_of(color: Any) -> str:
    """The status tone a chrome color stands for; ``muted`` for anything else."""
    try:
        return _TONES.get(tuple(color), TONE_MUTED)
    except TypeError:
        return TONE_MUTED


# --- helpers every board uses ---------------------------------------------------


def clamp_depth(value: object, default: int = DEFAULT_DEPTH, limit: int = MAX_DEPTH_LIMIT) -> int:
    """``MAX_DEPTH`` as an int in ``1..limit``; ``default`` when it does not parse."""
    try:
        depth = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return default
    return max(1, min(limit, depth))


def row_id(value: object) -> Optional[int]:
    """A positive row id from LIST_TICKETS (``12``, ``"12"``, ``"#12"``), else ``None``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    text = str(value or "").strip().lstrip("#")
    if text.isdigit() and int(text) > 0:
        return int(text)
    return None


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


SET_MAX_DEPTH = "set_max_depth"


def depth_input(module: str) -> NodeAction:
    """The view input the depth field sends (not public API, never offered to MCP)."""
    return NodeAction(
        name=SET_MAX_DEPTH,
        fn=f"{module}.set_max_depth",
        summary="Rows the well reserves before it scrolls (the depth field).",
        params=(ActionParam("depth", "int", "1 to 20; out of range is clamped."),),
        returns="the depth now set",
    )


class BoardModel(NodeModel):
    """A board's REPO cable, its one-shot poll, its rows and its status.

    Subclasses set the usual declarations and implement:

    - :meth:`_poll_snapshot` (on the loop): what one fetch needs, read now.
    - :meth:`_fetch` ``(snapshot)`` (on a worker): the GitHub and Redis reads,
      returning a list of messages. It must not touch ``self`` beyond
      :meth:`io_name` and pure helpers.
    - :meth:`_apply` ``(message)`` (on the loop): one message; call
      ``super()._apply`` for the base kinds.
    - :meth:`_failure_messages` ``(text, exc, url)``: what a crashed fetch shows.
    - :meth:`_clear_board`: what a new repo leaves.

    Rows, status and lamp text all live here; a view only draws ``state()``.
    """

    io: Any = None

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self._current_repo_url = ""
        self._max_depth = clamp_depth(self._parameters.get(PARAM_MAX_DEPTH, "") or DEFAULT_DEPTH)
        self._status = ""
        self._status_color: tuple = tuple(MUTED)
        self._conn_phase = CONN_OFF
        self._started = False
        self._inflight = False
        self._again = False
        self._poll_pending = False
        self._passive = ""
        self._redis: Any = None
        if PARAM_MAX_DEPTH in self.parameter_names:
            self._parameters[PARAM_MAX_DEPTH] = str(self._max_depth)

    # --- I/O ------------------------------------------------------------------

    def io_name(self, name: str) -> Any:
        """An I/O function by name: on ``io`` when a host set one, else the model's module."""
        for source in (self.io, sys.modules.get(type(self).__module__)):
            found = getattr(source, name, None) if source is not None else None
            if found is not None:
                return found
        return globals()[name]

    def _client(self) -> Any:
        """The model's Redis client (claims reads), connected on first use; ``None`` when down."""
        if self._redis is None:
            self._redis = self._connect(self.ctx.redis_url)
        return self._redis

    def _connect_redis(self) -> None:
        """Connect now (``PollBoard._connect_redis`` and older callers)."""
        self._redis = self._connect(self.ctx.redis_url)

    def _connect(self, url: str) -> Any:
        """A pinged client for ``url``, or ``None``. Blocking: a worker, or a test."""
        try:
            client = self.io_name("redis_connect")(url or None)
            client.ping()
            return client
        except Exception:  # noqa: BLE001 - down is an answer: the board says so
            return None

    def _drop_client(self) -> None:
        client, self._redis = self._redis, None
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass

    # --- lifecycle ------------------------------------------------------------

    def start(self) -> None:
        self._started = True
        if self._poll_pending:
            self._poll_pending = False
            self._launch()

    def stop(self) -> None:
        self._started = False
        self._again = False
        self._poll_pending = False
        self._drop_client()

    def on_parameters(self, changed: Mapping[str, str]) -> None:
        if PARAM_MAX_DEPTH in changed:
            self._max_depth = clamp_depth(changed[PARAM_MAX_DEPTH])
            self._parameters[PARAM_MAX_DEPTH] = str(self._max_depth)

    # --- inputs ---------------------------------------------------------------

    def on_value(self, pin: str, value: Any) -> None:
        if pin == "repo":
            self._follow_repo(str(value or "").strip())

    def on_when(self, pin: str) -> None:
        if pin == "when":
            self.poll_remote()

    def _follow_repo(self, url: str) -> None:
        """The REPO cable. The first URL only records; a change or a cut clears the board."""
        previous = self._current_repo_url
        if url == previous:
            return
        self._current_repo_url = url
        if previous:
            self._clear_board()
        self.changed()

    def _accepts_repo(self, fetched_for: object) -> bool:
        """A message carries the URL it was fetched for. Fixtures and previews omit it."""
        if fetched_for is None:
            return True
        return str(fetched_for) == self._current_repo_url

    # --- the depth field --------------------------------------------------------

    def set_max_depth(self, depth: int) -> int:
        """View input: rows the well reserves (``MAX_DEPTH``)."""
        self._max_depth = clamp_depth(depth)
        if PARAM_MAX_DEPTH in self.parameter_names:
            self._parameters[PARAM_MAX_DEPTH] = str(self._max_depth)
        self.changed()
        return self._max_depth

    # --- double hosting ---------------------------------------------------------

    def set_passive(self, reason: str) -> None:
        """Until the cutover the canvas hosts this model too. While the graph runs in a
        runner the canvas copy is passive: no polls, no presses, no WHEN. Not an action:
        only the canvas host calls it (``samdesk_ui.board.PollBoard``)."""
        text = str(reason or "").strip()
        if text == self._passive:
            return
        previous, self._passive = self._passive, text
        self._again = False
        self._poll_pending = False
        if text:
            self._conn_phase = CONN_OFF
            self._status, self._status_color = text, tuple(STATUS_WARN)
        elif self._status == previous:
            self._status_after_passive()
        self.changed()

    def _status_after_passive(self) -> None:
        """The status a board shows once its graph left the running set."""
        self._status, self._status_color = "Idle", tuple(MUTED)

    @property
    def passive(self) -> str:
        return self._passive

    # --- the poll ---------------------------------------------------------------

    def poll_remote(self) -> None:
        """POLL_REMOTE. Fetch once from the cabled repo, on a worker.

        A poll asked for during a fetch runs once more after it. Before
        ``start()`` it waits for the start. A passive canvas copy ignores it.
        """
        if self._passive:
            return
        self._conn_phase = self._connecting_phase()
        self.changed()
        if not self._started:
            self._poll_pending = True
            return
        if self._inflight:
            self._again = True
            return
        self._launch()

    def _connecting_phase(self) -> str:
        return CONN_CONNECTING if self._current_repo_url else CONN_OFF

    def _launch(self) -> None:
        url = self._current_repo_url
        snapshot = self._poll_snapshot()
        self._inflight = True
        self.ctx.port.submit(
            lambda: self._fetch(snapshot),
            on_done=self._landed,
            on_error=lambda exc: self._crashed(exc, url),
        )

    def _crashed(self, exc: BaseException, url: str) -> None:
        """A fetch raised. Say so; the next poll still runs."""
        text = f"Poll failed: {exc}"
        log_fe_error(self.node_name, text, exc, instance=self.ctx.member_id)
        self._landed(self._failure_messages(text, exc, url))

    def _landed(self, messages: Optional[Iterable[tuple]]) -> None:
        self._inflight = False
        for message in messages or ():
            self._apply(message)
        self.changed()
        if self._again and self._started and not self._passive:
            self._again = False
            self._launch()

    def _poll_snapshot(self) -> Any:  # pragma: no cover - every board overrides
        raise NotImplementedError

    def _fetch(self, snapshot: Any) -> list[tuple]:  # pragma: no cover - every board overrides
        raise NotImplementedError

    def _failure_messages(self, text: str, exc: BaseException, url: str) -> list[tuple]:
        return [("status", text, STATUS_FAIL, url)]

    def _apply(self, message: tuple) -> None:
        """One message from a fetch, on the loop. Subclasses add their kinds."""
        if not message:
            return
        if message[0] == "client":
            if message[1] is None:
                self._drop_client()
            else:
                self._redis = message[1]

    def _with_client(self, snapshot_client: Any, url: str) -> tuple[Any, list[tuple]]:
        """Worker side: the snapshot's client, or a new one (handed back in a message)."""
        if snapshot_client is not None:
            return snapshot_client, []
        client = self._connect(url)
        return client, ([("client", client)] if client is not None else [])

    # --- status -----------------------------------------------------------------

    def _set_status(self, text: str, color: Any, *_extra: Any) -> None:
        self._status = str(text)
        self._status_color = tuple(color)
        self.changed()

    def _clear_board(self) -> None:  # pragma: no cover - every board overrides
        raise NotImplementedError

    def _passive_refusal(self) -> bool:
        """True (and the status says why) when this copy must not act."""
        if not self._passive:
            return False
        self._status = self._passive
        self._status_color = tuple(STATUS_WARN)
        self.changed()
        return True

    def _dispatch(self, pin: str, contract: Mapping[str, Any]) -> list[str]:
        """WORK out: one hash per cabled input (``ctx.port.dispatch``)."""
        return list(self.emit_work(pin, contract))

    def board_state(self) -> dict[str, Any]:
        """The keys every board publishes; a subclass adds its own in ``state()``."""
        return {
            "repo": self._current_repo_url,
            "max_depth": self._max_depth,
            "status": self._status,
            "tone": tone_of(self._status_color),
            "conn": self._conn_phase,
            "polling": self._inflight,
            "passive": self._passive,
        }

    def _log_status(self, text: str, color: Any) -> None:
        """A failure status is an error in the canvas log; anything else clears it."""
        if tuple(color) == tuple(STATUS_FAIL):
            log_fe_error(self.node_name, text, instance=self.ctx.member_id)
        else:
            clear_fe_error(self.node_name, instance=self.ctx.member_id)


def sent_ages(sent: Mapping[str, float], now: float) -> dict[str, float]:
    """``SessionOrders.sent`` as seconds since each send (JSON-ready, process independent)."""
    return {str(order): max(0.0, float(now) - float(at)) for order, at in sent.items()}


def sent_from_ages(ages: object, now: float, ttl: float) -> dict[str, float]:
    """The inverse of :func:`sent_ages`; drops entries already past ``ttl``."""
    out: dict[str, float] = {}
    if not isinstance(ages, Mapping):
        return out
    for order, age in ages.items():
        try:
            seconds = float(age)
        except (TypeError, ValueError):
            continue
        if 0.0 <= seconds < ttl:
            out[str(order)] = float(now) - seconds
    return out
