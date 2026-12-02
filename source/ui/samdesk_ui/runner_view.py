"""The canvas as a viewer of one graph runner (#504, runner.md "How a view binds").

Graph runners project (#492), wave 4. A graph runs in its own process, the
runner. The canvas runs no node logic: it **views** one selected runner.

- :class:`RunnerLink` is the canvas's attachment to the viewed graph's runner,
  exactly as runner.md "Attaching a viewer" says: the cursor
  (``XREVRANGE RUNNER:EVENTS:<graph> + - COUNT 1``), the snapshot
  (``RUNNER:STATE:<graph>`` and each member hash its ``document`` names), then
  the tail (``XREAD`` from the cursor). One daemon thread reads; the frame
  thread drains what it read (:meth:`RunnerLink.drain`). Requests (design
  commands, action calls) go out through
  :func:`samdesk_contracts.runner.requester.send_request` on two serial worker
  threads, one per family, so an edit never overtakes the one before it and
  the frame thread never blocks. Detaching is closing the link: it writes
  nothing on any stream, so nothing starts or stops.
- :class:`RunnerBinding` replaces :class:`samdesk_ui.hosted_model.HostedModel`
  for a view on the viewed graph. It offers the same surface a
  :class:`~samdesk_ui.hosted_model.ModelView` uses (``state()``,
  ``parameters()``, ``call()``, the ``render(state)`` and ``frame(dt)``
  callbacks, ``attach()``, ``evaluate()``, ``close()``), backed by the member
  snapshot and ``member`` events instead of a model in this process.
  ``call`` validates the name and arguments against the model class's
  declarations and sends an ``RUNNER:ACTION`` ``call``; it returns ``None`` at
  once (the outcome arrives as the next ``member`` event). A refused or
  unanswered request goes to the status line.
- :class:`SnapshotModel` is what ``binding.model`` returns: a read-only view of
  the member's ``state`` for the older attribute names views and their
  compatibility shims read (``model.passive``, ``model._mode``). Calling a
  model method through it raises :class:`RemoteBindingError`: the logic runs
  in the runner.

Echo suppression. A view sends an action and keeps showing what the human
did (a typed character, a moved slider) until the runner's answer arrives. A
member event published before the runner served the request would draw the
older value over it, so a binding holds back ``render`` while any of its
requests is in flight and for :data:`QUIET_SEC` after the last reply, then
draws the newest snapshot.

No Dear PyGui here (``tests/test_runner_view.py`` runs it headless on a real
Redis).
"""

from __future__ import annotations

import collections
import logging
import queue
import threading
import time
from typing import Any, Callable, Mapping, Optional

from samdesk_contracts.actions import ActionError
from samdesk_contracts.node_logging import log_fe_error
from samdesk_contracts.parameters import coerce_parameters
from samdesk_contracts.runner import protocol as rp
from samdesk_contracts.runner.kinds import BUS_PACKET, BUS_VALUE, bus_class
from samdesk_contracts.runner.model import NodeModel
from samdesk_contracts.runner.requester import send_request

from samdesk_ui.cables import current_graph, member_id_from_node, pin_tag

log = logging.getLogger("samdesk.ui.runner_view")

# Render is held back this long after a binding's last reply (see the module doc).
QUIET_SEC = 0.3
# How often the reader checks the runner's heartbeat and the running set.
LIVENESS_SEC = 1.0
# XREAD BLOCK on the events stream, in milliseconds.
BLOCK_MS = 500
# Events read per XREAD.
READ_COUNT = 500
# Wait before reconnecting after Redis refused.
RECONNECT_SEC = 1.0

# Liveness of the viewed graph's runner (besides the graph statuses
# ``starting`` / ``running`` / ``reloading`` / ``stopping`` / ``failed``).
ATTACHING = "attaching"
NOT_RUNNING = "not running"
NOT_RESPONDING = "not responding"
REDIS_DOWN = "redis down"

ReportFn = Callable[[str, str], None]


class RemoteBindingError(RuntimeError):
    """A view asked a viewer binding for something only a local model can do."""


def describe_reply(what: str, reply: rp.Reply) -> str:
    """Status-line text for a refused or unanswered request."""
    if reply.error == rp.E_TIMEOUT:
        return f"{what}: no reply from the runner; the outcome is unknown"
    if reply.error == rp.E_REDIS_DOWN:
        return f"{what}: {reply.detail}"
    detail = f" — {reply.detail}" if reply.detail else ""
    return f"{what} refused: {reply.error}{detail}"


# --- the link --------------------------------------------------------------


class _Serial:
    """One worker thread that sends requests in order and waits for each reply."""

    def __init__(self, name: str, connect: Callable[[], Any], done: collections.deque) -> None:
        self._connect = connect
        self._done = done
        self._queue: "queue.Queue[Optional[tuple[rp.Request, Optional[Callable[[rp.Reply], None]]]]]" = queue.Queue()
        self._client: Any = None
        self.busy = 0
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self._thread.start()

    def put(self, request: rp.Request, on_reply: Optional[Callable[[rp.Reply], None]]) -> None:
        with self._lock:
            self.busy += 1
        self._queue.put((request, on_reply))

    def close(self) -> None:
        self._queue.put(None)

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                break
            request, on_reply = item
            try:
                if self._client is None:
                    self._client = self._connect()
                reply = send_request(self._client, request)
            except Exception as exc:  # noqa: BLE001 - a reply, never a raise
                reply = rp.reply_error(request.id, rp.E_REDIS_DOWN, f"Redis down; the request was not sent ({exc})")
            if reply.error == rp.E_REDIS_DOWN:
                self._drop_client()
            self._done.append((on_reply, reply, self))
        self._drop_client()

    def finished(self) -> None:
        with self._lock:
            self.busy = max(0, self.busy - 1)

    def _drop_client(self) -> None:
        client, self._client = self._client, None
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass


class RunnerLink:
    """The canvas's attachment to one graph's runner. See the module docstring.

    Frame thread: :meth:`drain` (call once a frame; returns the updates read
    since, and runs the callbacks of finished requests), :meth:`snapshot`,
    :meth:`version`, :meth:`design`, :meth:`call_action`, :meth:`lifecycle`.
    Updates are tuples:

    - ``("attached", GraphSnapshot)`` after (re)attaching;
    - ``("design", GraphSnapshot)`` after a ``design`` event (the new document);
    - ``("when", member_id, pin)``, ``("error", member_id, code, detail)``;
    - ``("liveness", state, detail)`` when the runner's liveness changes
      (a graph status, or :data:`NOT_RUNNING`, :data:`NOT_RESPONDING`,
      :data:`REDIS_DOWN`);
    - ``("detached",)`` when the runner's state disappeared (it was stopped).
    """

    def __init__(
        self,
        graph: str,
        *,
        redis_url: Optional[str] = None,
        connect: Optional[Callable[[], Any]] = None,
        report: Optional[ReportFn] = None,
        sender: str = "canvas",
    ) -> None:
        self.graph = rp.check_graph(graph)
        self.redis_url = redis_url
        self._connect_fn = connect
        self.report = report
        self.sender = sender
        self._lock = threading.Lock()
        self._updates: collections.deque = collections.deque()
        self._done: collections.deque = collections.deque()
        self._members: dict[str, dict[str, Any]] = {}
        self._versions: dict[str, int] = {}
        self._seq = 0
        self.document: Optional[rp.GraphSnapshot] = None
        self.rev = -1
        self.runner_id = ""
        self.liveness = ATTACHING
        self.liveness_detail = ""
        # The highest design revision a reply of ours named; ``idle`` waits for it.
        self.expected_rev = -1
        self.closed = False
        # The member whose view the board is building right now. A view reads
        # its state before the board hands it its tag (``build_ui``); the
        # binding made meanwhile takes this member id.
        self.building = ""
        self._stop = threading.Event()
        self._reader = threading.Thread(target=self._read_loop, name=f"viewer-{self.graph}", daemon=True)
        self._design = _Serial(f"viewer-{self.graph}-design", self._connect, self._done)
        self._action = _Serial(f"viewer-{self.graph}-action", self._connect, self._done)

    # --- lifecycle ----------------------------------------------------------

    def _connect(self, **kwargs: Any) -> Any:
        if self._connect_fn is not None:
            return self._connect_fn()
        from samdesk_contracts.supervisor_client import redis_connect

        return redis_connect(self.redis_url, **kwargs)

    def start(self) -> "RunnerLink":
        self._reader.start()
        return self

    def close(self) -> None:
        """Stop reading and sending. Writes nothing: the runner is untouched."""
        self.closed = True
        self._stop.set()
        self._design.close()
        self._action.close()

    # --- frame thread -----------------------------------------------------------

    def drain(self) -> list[tuple]:
        """Updates read since the last drain; also runs finished requests' callbacks."""
        while self._done:
            on_reply, reply, worker = self._done.popleft()
            worker.finished()
            if on_reply is not None and not self.closed:
                try:
                    on_reply(reply)
                except Exception:  # noqa: BLE001 - one bad callback must not stop the frame
                    log.exception("reply callback failed for %s", reply.id)
        out: list[tuple] = []
        while self._updates:
            out.append(self._updates.popleft())
        return out

    def snapshot(self, member_id: str) -> Optional[dict[str, Any]]:
        """The member's latest snapshot as a dict (``state``, ``outputs``, ...), or ``None``."""
        with self._lock:
            snap = self._members.get(str(member_id or ""))
            return None if snap is None else dict(snap)

    def version(self, member_id: str) -> int:
        """Grows each time the member's snapshot changes (0: none yet)."""
        with self._lock:
            return self._versions.get(str(member_id or ""), 0)

    def busy(self) -> bool:
        """A request is queued, in flight, or its callback has not run yet."""
        return bool(self._design.busy or self._action.busy or self._done)

    def idle(self) -> bool:
        """Attached, nothing in flight, nothing undrained, and every design reply's revision seen."""
        return (
            self.document is not None
            and not self.busy()
            and not self._updates
            and self.rev >= self.expected_rev
        )

    def design(self, request: rp.Request, on_reply: Optional[Callable[[rp.Reply], None]] = None) -> None:
        """Send a design command (in order with the other design commands)."""

        def replied(reply: rp.Reply) -> None:
            if reply.ok and isinstance(reply.result, Mapping):
                try:
                    if reply.result.get("changed"):
                        self.expected_rev = max(self.expected_rev, int(reply.result.get("rev", -1)))
                except (TypeError, ValueError):
                    pass
            if on_reply is not None:
                on_reply(reply)

        self._design.put(request, replied)

    def call_action(
        self,
        member_id: str,
        action: str,
        args: Optional[Mapping[str, Any]] = None,
        on_reply: Optional[Callable[[rp.Reply], None]] = None,
    ) -> rp.Request:
        """Send ``RUNNER:ACTION`` ``call`` (in order with this link's other actions)."""
        request = rp.action_call(self.graph, member_id, action, args, sender=self.sender)
        self._action.put(request, on_reply)
        return request

    def say(self, text: str, tone: str = "warn") -> None:
        if self.report is not None and text:
            try:
                self.report(text, tone)
            except Exception:  # noqa: BLE001
                log.exception("report failed")

    # --- reader thread ------------------------------------------------------------

    def _post(self, *update: Any) -> None:
        self._updates.append(tuple(update))

    def _set_liveness(self, state: str, detail: str = "") -> None:
        if (state, detail) == (self.liveness, self.liveness_detail):
            return
        self.liveness, self.liveness_detail = state, detail
        self._post("liveness", state, detail)

    def _store_member(self, snap: rp.MemberSnapshot) -> None:
        record = {
            "node_name": snap.node_name,
            "status": snap.status,
            "state": dict(snap.state),
            "outputs": dict(snap.outputs),
            "parameters": dict(snap.parameters),
            "backends": dict(snap.backends),
            "error": snap.error,
        }
        with self._lock:
            if self._members.get(snap.member_id) == record:
                return
            self._members[snap.member_id] = record
            self._seq += 1
            self._versions[snap.member_id] = self._seq

    def _read_members(self, client: Any, document: Mapping[str, Any], only_new: bool = False) -> None:
        members = document.get("members") if isinstance(document, Mapping) else None
        names = list(members or ())
        with self._lock:
            known = set(self._members)
            for gone in known - set(names):
                self._members.pop(gone, None)
                self._seq += 1
                self._versions[gone] = self._seq
        for member_id in names:
            if only_new and member_id in known:
                continue
            try:
                fields = client.hgetall(rp.member_key(self.graph, member_id))
            except rp.ProtocolError:
                continue
            if not fields:
                continue
            try:
                self._store_member(rp.parse_member_snapshot(fields))
            except rp.ProtocolError as exc:
                log.warning("Ignoring unreadable member hash %s: %s", member_id, exc.detail)

    def _read_state(self, client: Any) -> Optional[rp.GraphSnapshot]:
        fields = client.hgetall(rp.state_key(self.graph))
        if not fields:
            return None
        try:
            return rp.parse_graph_snapshot(fields)
        except rp.ProtocolError as exc:
            log.warning("Unreadable %s: %s", rp.state_key(self.graph), exc.detail)
            return None

    def _attach(self, client: Any) -> Optional[str]:
        """Steps 1 and 2 of "Attaching a viewer". Returns the cursor, or ``None`` when not running."""
        last = client.xrevrange(rp.events_stream(self.graph), "+", "-", count=1)
        cursor = last[0][0] if last else "0-0"
        snap = self._read_state(client)
        if snap is None:
            return None
        self._read_members(client, snap.document)
        self.document = snap
        self.rev = snap.rev
        self.runner_id = snap.runner_id
        self._post("attached", snap)
        return cursor

    def _check_liveness(self, client: Any) -> bool:
        """Read heartbeat, running set and state; True when the link must re-attach."""
        beat = client.hgetall(rp.heartbeat_key(self.graph))
        in_set = bool(client.sismember(rp.GRAPHS_KEY, self.graph))
        state_id, state_status = client.hmget(rp.state_key(self.graph), "runner_id", "status")
        if beat:
            try:
                status = rp.parse_heartbeat(beat).status
            except rp.ProtocolError:
                status = str(beat.get("status") or "")
            self._set_liveness(status or ATTACHING)
        elif state_status == rp.GRAPH_FAILED:
            self._set_liveness(rp.GRAPH_FAILED, "the Supervisor gave up restarting this graph's runner")
        elif in_set:
            self._set_liveness(NOT_RESPONDING, "no heartbeat from this graph's runner")
        else:
            self._set_liveness(NOT_RUNNING, "this graph is not in the running set")
        if self.document is not None and not state_id:
            return True  # stopped: its state is gone
        if self.document is not None and state_id and state_id != self.runner_id:
            return True  # a new runner (restart after a crash)
        return False

    def _read_loop(self) -> None:
        import redis

        client: Any = None
        cursor: Optional[str] = None
        next_check = 0.0
        while not self._stop.is_set():
            try:
                if client is None:
                    client = self._connect(socket_timeout=max(5.0, BLOCK_MS / 1000.0 + 5.0))
                now = time.monotonic()
                if now >= next_check:
                    next_check = now + LIVENESS_SEC
                    if self._check_liveness(client):
                        if self.document is not None and not client.exists(rp.state_key(self.graph)):
                            self._detach_state()
                        cursor = None
                if cursor is None:
                    cursor = self._attach(client)
                    if cursor is None:
                        self._stop.wait(0.25)
                        continue
                got = client.xread({rp.events_stream(self.graph): cursor}, count=READ_COUNT, block=BLOCK_MS)
                for _stream, entries in got or ():
                    for entry_id, fields in entries:
                        cursor = entry_id
                        self._event(client, fields)
            except (redis.ConnectionError, redis.TimeoutError, OSError) as exc:
                self._set_liveness(REDIS_DOWN, f"Redis down: {exc}")
                client = self._drop(client)
                cursor = None
                self._stop.wait(RECONNECT_SEC)
            except Exception:  # noqa: BLE001 - keep viewing
                log.exception("viewer of %s: read failed", self.graph)
                cursor = None
                self._stop.wait(RECONNECT_SEC)
        self._drop(client)

    def _detach_state(self) -> None:
        with self._lock:
            for member_id in list(self._members):
                self._seq += 1
                self._versions[member_id] = self._seq
            self._members.clear()
        self.document = None
        self.runner_id = ""
        self._post("detached")

    @staticmethod
    def _drop(client: Any) -> None:
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001
                pass
        return None

    def _event(self, client: Any, fields: Mapping[str, Any]) -> None:
        try:
            event = rp.parse_event(fields)
        except rp.ProtocolError as exc:
            log.debug("Ignoring unreadable event: %s", exc.detail)
            return
        if event.type == rp.EV_MEMBER:
            self._store_member(event.body["member"])
        elif event.type == rp.EV_DESIGN:
            rev = int(event.body["rev"])
            if rev <= self.rev:
                return
            snap = self._read_state(client)
            if snap is None:
                return
            self._read_members(client, snap.document, only_new=True)
            self.document = snap
            self.rev = snap.rev
            self.runner_id = snap.runner_id or self.runner_id
            self._post("design", snap)
        elif event.type == rp.EV_WHEN:
            self._post("when", event.body["member_id"], event.body["pin"])
        elif event.type == rp.EV_ERROR:
            self._post("error", event.body["member_id"], event.body["code"], event.body["detail"])
        elif event.type == rp.EV_STATUS:
            self._set_liveness(event.body["status"], event.body["detail"])


# --- the link the canvas views ------------------------------------------------

_LINK: Optional[RunnerLink] = None


def bind_link(link: Optional[RunnerLink]) -> None:
    """The canvas binds the link of the graph it views (``None``: the canvas views nothing).

    A :class:`~samdesk_ui.hosted_model.ModelView` built while a link is bound
    gets a :class:`RunnerBinding` on it instead of a local model.
    """
    global _LINK
    _LINK = link


def current_link() -> Optional[RunnerLink]:
    return _LINK


# --- the binding ---------------------------------------------------------------

# Older attribute names a view reads off its model, and the state key that holds each.
STATE_ALIASES: dict[str, str] = {
    "_conn_phase": "conn",
    "_current_repo_url": "repo",
    "_inflight": "polling",
}


class SnapshotModel:
    """``binding.model``: the member's state under the attribute names views read.

    ``model.<name>`` is, in order: a value a view set on it (kept locally,
    never sent), the state key ``<name>``, an alias (:data:`STATE_ALIASES`),
    ``<name>`` without its leading underscores, then a class constant of the
    model class. A model method raises :class:`RemoteBindingError` when called.
    """

    def __init__(self, binding: "RunnerBinding") -> None:
        object.__setattr__(self, "_binding", binding)
        object.__setattr__(self, "_local", {})

    def __getattr__(self, name: str) -> Any:
        local = object.__getattribute__(self, "_local")
        if name in local:
            return local[name]
        binding = object.__getattribute__(self, "_binding")
        state = binding.state()
        if name in state:
            return state[name]
        alias = STATE_ALIASES.get(name)
        if alias is not None and alias in state:
            return state[alias]
        bare = name.lstrip("_")
        if bare and bare != name and bare in state:
            return state[bare]
        try:
            attr = getattr(binding.model_cls, name)
        except AttributeError:
            raise AttributeError(
                f"{binding.node_name}: {name!r} is not in the runner's published state"
            ) from None
        if isinstance(attr, property):
            raise AttributeError(f"{binding.node_name}: {name!r} is not in the runner's published state")
        if callable(attr) and not isinstance(attr, type):

            def remote(*_args: Any, **_kwargs: Any) -> Any:
                raise RemoteBindingError(
                    f"{binding.node_name}.{name} runs in the graph runner, not in the canvas; "
                    "send an action instead"
                )

            return remote
        return attr

    def __setattr__(self, name: str, value: Any) -> None:
        object.__getattribute__(self, "_local")[name] = value


class RunnerBinding:
    """A view's binding to its member on the viewed runner (see the module docstring).

    The same surface as :class:`~samdesk_ui.hosted_model.HostedModel` for what
    a view uses; ``remote`` is ``True`` here (``False`` on ``HostedModel``) so a
    view can skip work that only a local model needs (polling a factory,
    checking the running set, the old worker seams).
    """

    remote = True

    def __init__(
        self,
        model_cls: type[NodeModel],
        *,
        link: Optional[RunnerLink],
        tag_prefix: str = "primary",
        parameters: Any = None,
        render: Optional[Callable[[dict[str, Any]], None]] = None,
        frame: Optional[Callable[[float], None]] = None,
        observe: Optional[Callable[[dict[str, Any]], None]] = None,
        **_local_only: Any,
    ) -> None:
        self.model_cls = model_cls
        self.link = link
        self._tag_prefix = str(tag_prefix)
        self._member_id = member_id_from_node(self._tag_prefix)
        if link is not None and link.building and self._tag_prefix == "primary":
            self._member_id = link.building
        self._initial_parameters = coerce_parameters(parameters)
        self._render = render
        self._frame = frame
        self._observe = observe
        self._lock = threading.RLock()
        self._drawn_version = -1
        self._observed_version = -1
        self._pending = 0
        self._quiet_until = 0.0
        self.started = False
        self.closed = False
        # The last failure of a view hook on this binding ("" when none).
        self.view_fault = ""
        self.listen_fault = ""
        self.listener = None
        self.dispatcher = None
        self.forwarder = None
        self.reader = None
        self.model = SnapshotModel(self)

    # --- identity ---------------------------------------------------------

    @property
    def node_name(self) -> str:
        return self.model_cls.node_name or self.model_cls.__name__

    @property
    def tag_prefix(self) -> str:
        return self._tag_prefix

    @tag_prefix.setter
    def tag_prefix(self, value: str) -> None:
        self._tag_prefix = str(value)
        self._member_id = member_id_from_node(self._tag_prefix)
        self._drawn_version = -1

    @property
    def member_id(self) -> str:
        return self._member_id

    @member_id.setter
    def member_id(self, value: str) -> None:
        self._member_id = str(value or "")
        self._drawn_version = -1

    @property
    def graph(self) -> str:
        return self.link.graph if self.link is not None else ""

    # --- what a view uses --------------------------------------------------

    def snapshot(self) -> Optional[dict[str, Any]]:
        if self.link is None or not self._member_id:
            return None
        return self.link.snapshot(self._member_id)

    def state(self) -> dict[str, Any]:
        """The member's published ``state`` (``{}`` before the first snapshot)."""
        snap = self.snapshot()
        return dict(snap["state"]) if snap else {}

    def parameters(self) -> dict[str, str]:
        """The member's live graph parameters (the ones it was built with, before a snapshot)."""
        snap = self.snapshot()
        if snap:
            return dict(snap["parameters"])
        return dict(self._initial_parameters)

    @property
    def error(self) -> str:
        """A view hook's failure here, else the member's error in the runner."""
        if self.view_fault:
            return self.view_fault
        snap = self.snapshot()
        return str(snap.get("error") or "") if snap else ""

    def status(self) -> str:
        snap = self.snapshot()
        return str(snap["status"]) if snap else ""

    def call(self, name: str, args: Optional[Mapping[str, Any]] = None) -> None:
        """Send an action request. Validated here first (``ActionError`` as locally); returns ``None``."""
        action = self.model_cls.find(name)
        if action is None:
            known = ", ".join(a.name for a in (*self.model_cls.actions, *self.model_cls.inputs)) or "none"
            raise ActionError(f"{self.node_name} has no action {name!r}. Actions: {known}.")
        kwargs = action.check_args(args)
        if self.link is None or self.closed:
            raise RemoteBindingError(f"{self.node_name}: not attached to a runner")
        self._pending += 1

        def replied(reply: rp.Reply) -> None:
            self._pending = max(0, self._pending - 1)
            self._quiet_until = time.monotonic() + QUIET_SEC
            if not reply.ok:
                self.link.say(describe_reply(f"{self.node_name} {action.name}", reply))

        self.link.call_action(self._member_id, action.name, kwargs, replied)
        return None

    def set_parameters(self, values: Mapping[str, Any]) -> dict[str, str]:
        """A ``set_parameters`` design command. Returns the parameters as they will read."""
        merged = self.parameters()
        clean = {str(k): str(v) for k, v in dict(values).items()}
        merged.update(clean)
        if self.link is not None and clean and self._member_id:
            graph = self.link.graph
            what = f"{self.node_name} parameters"
            self.link.design(
                rp.design_set_parameters(graph, self._member_id, clean, sender=self.link.sender),
                lambda reply: None if reply.ok else self.link.say(describe_reply(what, reply)),
            )
        return merged

    def poke(self, fn: Callable[[Any], Any]) -> Any:
        raise RemoteBindingError(
            f"{self.node_name}: the model runs in the graph runner; a viewer cannot poke it"
        )

    # --- local-only names (no-ops for a viewer) -------------------------------

    def refresh_inputs(self) -> None:
        """Cables reach the model in the runner."""

    def listen(self) -> None:
        """The runner holds the WORK subscription."""

    def runner_owned(self, *, max_age: float = 1.0) -> bool:
        """No second copy exists: the passive-copy rule does not apply to a viewer."""
        return False

    def remember_owned(self, owned: bool) -> None:
        pass

    def passive_reason(self) -> str:
        return ""

    def redis(self) -> Any:
        raise RemoteBindingError(f"{self.node_name}: a viewer does not dispatch")

    def deliver_address(self, fields: Mapping[str, Any]) -> None:
        raise RemoteBindingError(f"{self.node_name}: WORK is delivered to the runner")

    def start(self) -> None:
        self.started = True

    # --- canvas lifecycle --------------------------------------------------

    def attach(
        self,
        *,
        apply_zoom: Optional[Callable[[float], None]] = None,
        zoomable: Optional[list] = None,
        listen: bool = True,
    ) -> Callable[[], None]:
        """Register the frame hook with the canvas cables; returns the close callable."""
        _ = listen
        bus = current_graph()
        key = self._tag_prefix
        if bus is not None:
            bus.attach(key, evaluate=self.evaluate, apply_zoom=apply_zoom, zoomable=zoomable)
        self.started = True
        # Draw the snapshot now, as a hosted model renders when it starts, so
        # a view's first frame compares its widgets with what was drawn.
        snap = self.snapshot()
        if snap is not None and self._render is not None and self.link is not None:
            self._drawn_version = self.link.version(self._member_id)
            self._guard("render", self._render, dict(snap["state"]))

        def close() -> None:
            self.close()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def close(self) -> None:
        self.closed = True

    def busy(self) -> bool:
        """A request of this view is in flight, or its render is held back."""
        return self._pending > 0 or time.monotonic() < self._quiet_until

    def evaluate(self, dt: float) -> None:
        """One frame: the view's frame hook, outputs onto the cables, render a new snapshot."""
        if self.closed:
            return
        if self._frame is not None:
            self._guard("view frame", self._frame, float(dt))
        snap = self.snapshot()
        if snap is None:
            return
        self._write_outputs(snap.get("outputs") or {})
        version = self.link.version(self._member_id) if self.link is not None else 0
        if version != self._observed_version and self._observe is not None:
            self._observed_version = version
            self._guard("observe", self._observe, dict(snap["state"]))
        if version == self._drawn_version or self.busy():
            return
        self._drawn_version = version
        if self._render is not None:
            self._guard("render", self._render, dict(snap["state"]))

    def redraw(self) -> None:
        """Render the current snapshot at the next frame even if it is unchanged."""
        self._drawn_version = -1

    def _write_outputs(self, outputs: Mapping[str, Any]) -> None:
        bus = current_graph()
        if bus is None:
            return
        for pin in self.model_cls.pins:
            if pin.role != "out" or bus_class(pin.kind) not in (BUS_VALUE, BUS_PACKET):
                continue
            bus.write(pin_tag(self._tag_prefix, pin.name, "out"), outputs.get(pin.name))

    def _guard(self, where: str, fn: Callable[..., Any], *args: Any) -> None:
        try:
            fn(*args)
        except Exception as exc:  # noqa: BLE001 - a view bug must not stop the frame
            text = f"{where} raised {type(exc).__name__}: {exc}"
            if text != self.view_fault:
                log.error("%s %s: %s", self.node_name, self._tag_prefix, text, exc_info=exc)
                log_fe_error(self.node_name, text, exc, instance=self._tag_prefix)
            self.view_fault = text
