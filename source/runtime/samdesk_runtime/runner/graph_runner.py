"""One running graph: the Redis protocol around a :class:`~samdesk_runtime.host.ModelHost`.

``source/contracts/redis/runner.md`` is the protocol. :class:`GraphRunner`:

1. creates group ``runner`` on ``RUNNER:CONTROL`` / ``DESIGN`` / ``ACTION:<graph>``
   at ``$`` and starts the heartbeat (``Liveness``) before anything slow;
2. loads ``<graphs_root>/<graph>.json`` through ``samdesk_contracts.graph_file``
   (the validation the canvas uses), builds each member's model from the
   :class:`ModelCatalog` (``no_model`` is reported, not fatal), restores
   member state from a crashed predecessor's ``RUNNER:MEMBER`` hashes, else
   from the ``RUNNER:KEPT`` snapshots a clean stop left (both only when
   ``node_name`` matches), seats the cables, and starts the models;
3. asks the Supervisor for back-ends (``RUNNER:BACKEND`` ``ensure``) on one
   serial worker, so a ``release`` never overtakes the ``ensure`` before it;
4. publishes ``RUNNER:STATE``, ``RUNNER:MEMBER`` (at most one write per member
   per 100 ms, latest wins) and ``RUNNER:EVENTS``;
5. serves control (``stop``, ``reload``), design, and action requests on the
   loop thread, reading them on a reader thread.

Every model hook, every publish, and every request runs on the scheduler's
loop thread. Threads besides it: the request reader, the heartbeat, the
back-end worker, the scheduler's own workers and pub/sub thread.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from samdesk_contracts.chrome import canonical_node_name
from samdesk_contracts.graph_file import (
    TYPE_DISCRIMINATOR,
    GraphDocument,
    GraphError,
    check_member_shape,
    read_graph_document,
    seat_pin_name,
    write_graph_document,
)
from samdesk_contracts.runner import protocol as rp
from samdesk_contracts.runner.model import check_model_class

from samdesk_runtime.bus import Cable, json_ready
from samdesk_runtime.errors import RunnerError
from samdesk_runtime.host import Member, ModelHost
from samdesk_runtime.runner.catalog import ModelCatalog
from samdesk_runtime.runner.liveness import Liveness, utc_now
from samdesk_runtime.scheduler import Handle, Scheduler

log = logging.getLogger("samdesk.runner")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_BAD_GRAPH = 2
# After control ``stop`` or an exit request, the process is gone within this
# long even if the loop is wedged (runner.md: exit within 5 s of ``stop``).
HARD_EXIT_SEC = 4.0
# A reload replies once its re-``ensure``s are answered, or after this long
# (the Supervisor waits 10 s for the reply).
RELOAD_BACKEND_WAIT_SEC = 7.0
# Retry a member write this long after Redis refused it.
PUBLISH_RETRY_SEC = 1.0
_READ_BLOCK_MS = 500
_REPLY_POLL_MS = 1000


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def redis_now_ms(client: Any) -> int:
    seconds, micros = client.time()
    return int(seconds) * 1000 + int(micros) // 1000


def make_redis_factory(redis_url: str) -> Callable[[], Any]:
    def factory() -> Any:
        import redis

        return redis.Redis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=5,
            health_check_interval=15,
        )

    return factory


class GraphRunner:
    """A graph runner. ``main()`` runs it to the end and returns the exit code.

    Tests build one in-process (``supervisor_grace=None`` drops the
    ``SUPERVISOR:ALIVE`` exit; ``hard_exit=False`` never calls ``os._exit``),
    call :meth:`open`, run :meth:`serve` on a thread, and talk to it through
    Redis exactly as a Supervisor or viewer would.
    """

    def __init__(
        self,
        graph: str,
        *,
        runner_id: str,
        redis_url: str,
        graphs_root: Path,
        catalog: Optional[ModelCatalog] = None,
        redis_factory: Optional[Callable[[], Any]] = None,
        heartbeat_interval: float = rp.RUNNER_HEARTBEAT_INTERVAL_SEC,
        redis_down_exit: float = rp.REDIS_DOWN_EXIT_SEC,
        supervisor_grace: Optional[float] = rp.REDIS_DOWN_EXIT_SEC,
        publish_min: float = rp.MEMBER_PUBLISH_MIN_SEC,
        reload_backend_wait: float = RELOAD_BACKEND_WAIT_SEC,
        hard_exit: bool = True,
    ) -> None:
        self.graph = rp.check_graph(graph)
        self.runner_id = str(runner_id or "").strip()
        if not self.runner_id:
            raise ValueError("a runner needs the runner_id its Supervisor gave it (SAMDESK_RUNNER_ID)")
        self.redis_url = redis_url
        self.path = Path(graphs_root) / f"{self.graph}.json"
        self.catalog = catalog or ModelCatalog()
        self._factory = redis_factory or make_redis_factory(redis_url)
        self.redis = self._factory()
        self.scheduler = Scheduler(redis_factory=self._factory, name=f"runner-{self.graph}")
        self.scheduler.exception_handler = self._loop_exception
        self.host = ModelHost(self.graph, self.scheduler, redis_url=redis_url)
        self.host.on_changed = self._member_changed
        self.host.on_output = lambda mid, _pin, _value: self._member_changed(mid)
        self.host.on_when = self._when
        self.host.on_error = self._error
        self.publish_min = float(publish_min)
        self.reload_backend_wait = float(reload_backend_wait)
        self.hard_exit = hard_exit
        self.status = rp.GRAPH_STARTING
        self.rev = 0
        self.started_at = utc_now()
        self.document = GraphDocument(members={}, connections=[])
        # Records kept in the file but not on the bus: members whose id the
        # protocol refuses, and cables that could not be seated. Saved back
        # unchanged, as the canvas keeps a member whose node is missing.
        self.opaque_members: set[str] = set()
        self.opaque_connections: list[dict[str, Any]] = []
        self.backends: dict[str, dict[str, str]] = {}
        self.exit_code: Optional[int] = None
        self._closing = False
        self._dirty: set[str] = set()
        # member_id -> RUNNER:KEPT key read at load, deleted once the member hash exists.
        self._kept_keys: dict[str, str] = {}
        self._flush_handles: dict[str, Handle] = {}
        self._last_write: dict[str, float] = {}
        self._backend_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"runner-{self.graph}-backend")
        self._reader_stop = threading.Event()
        self._reader: Optional[threading.Thread] = None
        self._signal_exit: Optional[int] = None
        self._streams = {
            rp.control_stream(self.graph): rp.CONTROL,
            rp.design_stream(self.graph): rp.DESIGN,
            rp.action_stream(self.graph): rp.ACTION,
        }
        self.liveness = Liveness(
            self.graph,
            self.runner_id,
            self._factory(),
            lambda: self.status,
            self.request_exit,
            interval=heartbeat_interval,
            redis_down_exit=redis_down_exit,
            supervisor_grace=supervisor_grace,
        )

    # --- running ------------------------------------------------------------

    def main(self) -> int:
        """Open, serve until stopped, close. Returns the process exit code."""
        try:
            self.open()
        except GraphError as exc:
            log.error("Graph %s cannot load: %s", self.graph, exc)
            self._publish_error("", rp.E_FAILED, f"graph file cannot load: {exc}")
            self.close()
            return EXIT_BAD_GRAPH
        self.serve()
        self.close()
        return EXIT_OK if self.exit_code is None else self.exit_code

    def open(self) -> None:
        """Groups, heartbeat, graph, models, cables, first publish, back-end requests, reader."""
        self._ensure_groups()
        self.liveness.start()
        self._load()
        self._set_status(rp.GRAPH_RUNNING, "")
        self._start_reader()

    def serve(self) -> None:
        """Run the loop until a stop or exit request."""
        signal_check = self.scheduler.call_every(0.25, self._check_signal)
        try:
            self.scheduler.run()
        finally:
            signal_check.cancel()

    def close(self) -> None:
        self._closing = True
        self._reader_stop.set()
        self.liveness.halt()
        if self._reader is not None:
            self._reader.join(timeout=2)
        self.liveness.join()
        self._backend_pool.shutdown(wait=False, cancel_futures=True)
        self.scheduler.close()
        for client in (self.redis, self.liveness.client):
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass

    def on_signal(self, code: int = EXIT_FAILED) -> None:
        """For a signal handler: ask the loop to exit (seen within 0.25 s). Signal-safe."""
        self._signal_exit = code

    def _check_signal(self, _dt: float) -> None:
        if self._signal_exit is not None and self.exit_code is None:
            self._exit_now(self._signal_exit, "signal received")

    def request_exit(self, code: int, reason: str) -> None:
        """Exit without a stop request (Redis down, no Supervisor). Any thread.

        Models are stopped; the member hashes and ``RUNNER:STATE`` are kept,
        as after a crash, so a later runner restores them.
        """
        try:
            self.scheduler.call_soon(self._exit_now, code, reason)
        except Exception:  # noqa: BLE001
            pass
        self._arm_hard_exit(code)

    def _arm_hard_exit(self, code: int) -> None:
        if not self.hard_exit:
            return

        def die() -> None:
            time.sleep(HARD_EXIT_SEC)
            log.error("runner did not exit in %.0f s; forcing exit %d", HARD_EXIT_SEC, code)
            logging.shutdown()
            os._exit(code)

        threading.Thread(target=die, name="runner-hard-exit", daemon=True).start()

    def _exit_now(self, code: int, reason: str) -> None:
        if self.exit_code is not None:
            return
        log.warning("Runner for %s exiting (%s), code %d", self.graph, reason, code)
        self.exit_code = code
        self._closing = True
        self.host.stop()
        self.scheduler.stop()

    def _loop_exception(self, exc: BaseException, where: str) -> None:
        log.error("%s raised %s", where, _describe(exc), exc_info=exc)

    # --- Redis setup --------------------------------------------------------

    def _ensure_groups(self) -> None:
        import redis

        deadline = time.monotonic() + self.liveness.redis_down_exit
        while True:
            try:
                for stream in self._streams:
                    try:
                        self.redis.xgroup_create(stream, rp.RUNNER_GROUP, id="$", mkstream=True)
                    except redis.ResponseError as exc:
                        if "BUSYGROUP" not in str(exc):
                            raise
                return
            except redis.ConnectionError as exc:
                if time.monotonic() >= deadline:
                    raise SystemExit(f"Redis down at start: {exc}") from exc
                log.error("Redis down at start: %s", exc)
                time.sleep(1.0)

    # --- loading ------------------------------------------------------------

    def _load(self) -> None:
        document = read_graph_document(self.path)
        self.document = document
        previous = self._previous_states()
        for member_id, kept in self._take_kept_states().items():
            previous.setdefault(member_id, kept)
        for member_id, record in document.members.items():
            try:
                rp.check_member_id(member_id)
            except rp.ProtocolError as exc:
                self.opaque_members.add(member_id)
                log.warning("Member %r is kept in the file but not run: %s", member_id, exc.detail)
                continue
            self._build_member(record, previous.get(member_id))
        for conn in document.connections:
            ends = (conn["src"]["member_id"], conn["dst"]["member_id"])
            if all(self.host.bus.has_member(end) for end in ends):
                try:
                    self.host.connect(self._seat(conn))
                except RunnerError as exc:
                    log.warning("Cable %s not seated: %s", conn, exc.detail)
                    self._publish_error(conn["dst"]["member_id"], exc.code, f"cable not seated: {exc.detail}")
                    self.opaque_connections.append(dict(conn))
            elif all(self.host.bus.has_member(end) or end in self.opaque_members for end in ends):
                self.opaque_connections.append(dict(conn))
            else:
                log.warning("Graph %s dropped a cable whose ends are not in the graph: %s", self.graph, conn)
        self._drop_stale_member_hashes()
        self.host.start()
        self._publish_state()
        for member in self.host.members():
            self._flush(member.member_id, force=True)
        self._consume_kept()
        for member in self.host.members():
            self._ensure_backends(member.member_id)
        log.info(
            "Graph %s loaded from %s: %d member(s), %d cable(s) (%s)",
            self.graph,
            self.path,
            len(self.host.members()),
            len(self.host.bus.cables()),
            ", ".join(f"{m.member_id}={m.status}" for m in self.host.members()) or "empty",
        )

    def _previous_states(self) -> dict[str, tuple[str, dict[str, Any]]]:
        """``member_id -> (node_name, state)`` from member hashes a crashed runner left."""
        found: dict[str, tuple[str, dict[str, Any]]] = {}
        try:
            for key in self.redis.scan_iter(match=self._member_pattern(), count=200):
                fields = self.redis.hgetall(key)
                try:
                    snap = rp.parse_member_snapshot(fields)
                except rp.ProtocolError as exc:
                    log.warning("Ignoring unreadable %s: %s", key, exc.detail)
                    continue
                if snap.graph == self.graph:
                    found[snap.member_id] = (snap.node_name, dict(snap.state))
        except Exception:  # noqa: BLE001
            log.warning("Could not read earlier member hashes; starting fresh", exc_info=True)
        return found

    def _kept_pattern(self) -> str:
        escaped = "".join("\\" + ch if ch in "*?[]\\" else ch for ch in self.graph)
        return f"RUNNER:KEPT:{escaped}:*"

    def _take_kept_states(self) -> dict[str, tuple[str, dict[str, Any]]]:
        """``member_id -> (node_name, state)`` a clean stop kept; each is single-use.

        A key is deleted by ``_consume_kept`` once its member's own hash has
        been written: from then on the member hash is the live copy (a crash
        restores it), and a later stop that is killed instead of clean must not
        bring back older state. Until then the key survives a crash in loading.
        """
        found: dict[str, tuple[str, dict[str, Any]]] = {}
        self._kept_keys = {}
        try:
            for key in list(self.redis.scan_iter(match=self._kept_pattern(), count=200)):
                fields = self.redis.hgetall(key)
                try:
                    snap = rp.parse_member_snapshot(fields)
                except rp.ProtocolError as exc:
                    log.warning("Ignoring unreadable %s: %s", key, exc.detail)
                    self.redis.delete(key)
                    continue
                if snap.graph == self.graph and key == rp.kept_key(snap.graph, snap.member_id):
                    found[snap.member_id] = (snap.node_name, dict(snap.state))
                    self._kept_keys[snap.member_id] = key
                else:
                    self.redis.delete(key)
        except Exception:  # noqa: BLE001
            log.warning("Could not read kept member state; starting fresh", exc_info=True)
        return found

    def _consume_kept(self) -> None:
        """Delete each kept key whose member has its own hash now, or is not in the graph."""
        for member_id, key in list(self._kept_keys.items()):
            try:
                if self.host.bus.has_member(member_id) and not self.redis.exists(
                    rp.member_key(self.graph, member_id)
                ):
                    continue  # not written yet: keep the copy
                self.redis.delete(key)
            except Exception:  # noqa: BLE001
                log.warning("Could not delete %s", key, exc_info=True)
        self._kept_keys = {}

    def _keep_states(self) -> None:
        """A clean stop: write every working member's snapshot to ``RUNNER:KEPT``.

        Only a member with a built model and no error; a ``no_model`` member has
        no state of its own to keep. One member's failure keeps the others.
        """
        for member in self.host.members():
            try:
                if member.model is None or member.status == rp.MEMBER_ERROR:
                    continue
                snap = self.host.snapshot(member.member_id)
                if not snap["state"]:
                    continue
                snapshot = rp.MemberSnapshot(
                    self.graph,
                    member.member_id,
                    member.node_name,
                    snap["status"],
                    state=snap["state"],
                    parameters=snap["parameters"],
                )
                key = rp.kept_key(self.graph, member.member_id)
                pipe = self.redis.pipeline()
                pipe.delete(key)
                pipe.hset(key, mapping=snapshot.fields())
                pipe.expire(key, rp.KEPT_TTL_SEC)
                pipe.execute()
            except Exception:  # noqa: BLE001
                log.warning("Could not keep the state of %s in %s", member.member_id, self.graph, exc_info=True)

    def _member_pattern(self) -> str:
        escaped = "".join("\\" + ch if ch in "*?[]\\" else ch for ch in self.graph)
        return f"RUNNER:MEMBER:{escaped}:*"

    def _drop_stale_member_hashes(self) -> None:
        try:
            for key in list(self.redis.scan_iter(match=self._member_pattern(), count=200)):
                member_id = key.rsplit(":", 1)[-1]
                if not self.host.bus.has_member(member_id):
                    self.redis.delete(key)
        except Exception:  # noqa: BLE001
            log.warning("Could not drop stale member hashes", exc_info=True)

    def _build_member(
        self,
        record: Mapping[str, Any],
        previous: Optional[tuple[str, dict[str, Any]]] = None,
        *,
        start: bool = False,
    ) -> Member:
        member_id = str(record["member_id"])
        node_name = str(record.get("node_name") or "")
        entry = self.catalog.lookup(node_name)
        state = None
        if previous is not None and entry.model is not None:
            prev_name, prev_state = previous
            if canonical_node_name(prev_name) == canonical_node_name(node_name):
                state = prev_state
                log.info("Restoring %s (%s) from the previous runner's member hash", member_id, node_name)
        member = self.host.add_member(
            member_id,
            node_name,
            entry.model,
            parameters=dict(record.get("parameters") or {}),
            state=state,
            start=start,
        )
        if entry.failed:
            self._mark_error(member, entry.problem)
        elif entry.problem:
            member.error = entry.problem
        return member

    def _mark_error(self, member: Member, detail: str) -> None:
        member.status = rp.MEMBER_ERROR
        member.error = detail
        self._publish_error(member.member_id, rp.E_FAILED, detail)
        self._member_changed(member.member_id)

    def _declared(self, member_id: str, role: str) -> Optional[dict[str, str]]:
        """Pin name → kind the member's model declares for ``role``; ``None`` when undeclared."""
        if not self.host.bus.has_member(member_id):
            return None
        cls = self.host.member(member_id).model_cls
        if cls is None or check_model_class(cls):
            return None
        return {pin.name: pin.kind for pin in cls.pins if pin.role == role}

    def _seat(self, connection: Mapping[str, Any]) -> Cable:
        """A connection record as a cable, legacy pin names seated on the pins the models declare.

        When an end is seated on a replacement pin, the cable takes that pin's
        kind (a saved ``why`` cable on a pin now declared ``work_order``), as
        the canvas takes the kind of the pin it seats on. Both declared ends
        must still agree on it, or the bus refuses the cable.
        """
        cable = Cable.from_record(connection)
        src_pins = self._declared(cable.src_member, "out")
        dst_pins = self._declared(cable.dst_member, "in")
        src_name = seat_pin_name(cable.src_pin, src_pins)
        dst_name = seat_pin_name(cable.dst_pin, dst_pins)
        kind = cable.kind
        if (src_name, dst_name) != (cable.src_pin, cable.dst_pin):
            kinds = {
                pins[name]
                for pins, name in ((src_pins, src_name), (dst_pins, dst_name))
                if pins is not None and name in pins
            }
            if len(kinds) == 1:
                kind = kinds.pop()
        return Cable(cable.src_member, src_name, cable.dst_member, dst_name, kind)

    # --- document -------------------------------------------------------------

    def document_payload(self) -> dict[str, Any]:
        """The live graph in graph-file shape: seated cables, then the ones kept aside."""
        return {
            "members": {mid: dict(record) for mid, record in self.document.members.items()},
            "connections": self.host.bus.records() + [dict(c) for c in self.opaque_connections],
        }

    def _persist(self) -> None:
        document = GraphDocument(**self.document_payload())
        write_graph_document(self.path, document)

    # --- publishing -----------------------------------------------------------

    def _set_status(self, status: str, detail: str) -> None:
        self.status = status
        self.liveness.beat_now()
        if self._closing and status != rp.GRAPH_STOPPING:
            return
        try:
            pipe = self.redis.pipeline()
            pipe.hset(rp.state_key(self.graph), mapping=self._state_fields())
            pipe.xadd(
                rp.events_stream(self.graph),
                rp.status_event(self.graph, status, detail),
                maxlen=rp.EVENTS_MAXLEN,
                approximate=True,
            )
            pipe.execute()
        except Exception:  # noqa: BLE001
            log.warning("Could not publish status %s", status, exc_info=True)

    def _state_fields(self) -> dict[str, str]:
        return rp.GraphSnapshot(
            self.graph,
            self.runner_id,
            self.status,
            self.rev,
            self.document_payload(),
            str(self.path),
            self.started_at,
        ).fields()

    def _publish_state(self) -> None:
        if self._closing:
            return
        try:
            self.redis.hset(rp.state_key(self.graph), mapping=self._state_fields())
        except Exception:  # noqa: BLE001
            log.warning("Could not publish %s", rp.state_key(self.graph), exc_info=True)

    def _publish_design(self) -> None:
        self._publish_state()
        if self._closing:
            return
        try:
            self.redis.xadd(
                rp.events_stream(self.graph),
                rp.design_event(self.graph, self.rev),
                maxlen=rp.EVENTS_MAXLEN,
                approximate=True,
            )
        except Exception:  # noqa: BLE001
            log.warning("Could not publish the design event", exc_info=True)

    def _publish_error(self, member_id: str, code: str, detail: str) -> None:
        if self._closing:
            return
        try:
            self.redis.xadd(
                rp.events_stream(self.graph),
                rp.error_event(self.graph, code, detail, member_id),
                maxlen=rp.EVENTS_MAXLEN,
                approximate=True,
            )
        except Exception:  # noqa: BLE001
            log.warning("Could not publish an error event (%s %s)", code, detail, exc_info=True)

    def _when(self, member_id: str, pin: str) -> None:
        if self._closing:
            return
        try:
            self.redis.xadd(
                rp.events_stream(self.graph),
                rp.when_event(self.graph, member_id, pin),
                maxlen=rp.EVENTS_MAXLEN,
                approximate=True,
            )
        except Exception:  # noqa: BLE001
            log.debug("Could not publish a when event", exc_info=True)

    def _error(self, member_id: str, code: str, detail: str) -> None:
        self._publish_error(member_id if self.host.bus.has_member(member_id) else "", code, detail)

    def _member_changed(self, member_id: str) -> None:
        """Coalesce: at most one member write per ``publish_min`` seconds; the latest state wins."""
        if self._closing:
            return
        self._dirty.add(member_id)
        if member_id in self._flush_handles:
            return
        last = self._last_write.get(member_id)
        delay = 0.0 if last is None else max(0.0, last + self.publish_min - self.scheduler.time())
        self._flush_handles[member_id] = self.scheduler.call_later(delay, self._flush, member_id)

    def _flush(self, member_id: str, *, force: bool = False) -> None:
        handle = self._flush_handles.pop(member_id, None)
        if force and handle is not None:
            handle.cancel()
        if self._closing or not self.host.bus.has_member(member_id):
            self._dirty.discard(member_id)
            return
        if not force and member_id not in self._dirty:
            return
        self._dirty.discard(member_id)
        snap = self.host.snapshot(member_id)
        member = self.host.member(member_id)
        try:
            snapshot = rp.MemberSnapshot(
                self.graph,
                member_id,
                member.node_name,
                snap["status"],
                state=snap["state"],
                outputs=snap["outputs"],
                parameters=snap["parameters"],
                backends=dict(self.backends.get(member_id, {})),
                error=snap["error"],
            )
            fields = snapshot.fields()
        except rp.ProtocolError as exc:
            detail = f"snapshot is not publishable: {exc.detail}"
            member.error = detail
            self._publish_error(member_id, rp.E_FAILED, detail)
            snapshot = rp.MemberSnapshot(
                self.graph,
                member_id,
                member.node_name,
                snap["status"],
                parameters=snap["parameters"],
                backends=dict(self.backends.get(member_id, {})),
                error=detail,
            )
            fields = snapshot.fields()
        try:
            pipe = self.redis.pipeline()
            pipe.hset(rp.member_key(self.graph, member_id), mapping=fields)
            pipe.xadd(
                rp.events_stream(self.graph),
                rp.member_event(snapshot),
                maxlen=rp.EVENTS_MAXLEN,
                approximate=True,
            )
            pipe.execute()
        except Exception:  # noqa: BLE001
            log.warning("Could not publish member %s; retrying", member_id, exc_info=True)
            self._dirty.add(member_id)
            self._flush_handles[member_id] = self.scheduler.call_later(PUBLISH_RETRY_SEC, self._flush, member_id)
            return
        self._last_write[member_id] = self.scheduler.time()

    # --- back-ends --------------------------------------------------------------

    def _backend_request(self, request: rp.Request, on_reply: Callable[[rp.Reply], None]) -> None:
        """Send a ``RUNNER:BACKEND`` request on the serial worker; ``on_reply`` runs on the loop."""
        client = self.redis

        def work() -> None:
            try:
                client.xadd(request.stream, request.fields(), maxlen=rp.STREAM_MAXLEN, approximate=True)
                reply = self._await_reply(client, request.id, request.timeout_ms)
            except Exception as exc:  # noqa: BLE001
                reply = rp.reply_error(request.id, rp.E_REDIS_DOWN, _describe(exc))
            try:
                self.scheduler.call_soon(on_reply, reply)
            except Exception:  # noqa: BLE001
                pass

        try:
            self._backend_pool.submit(work)
        except RuntimeError:  # shut down
            pass

    @staticmethod
    def _await_reply(client: Any, request_id: str, timeout_ms: int) -> rp.Reply:
        key = rp.reply_key(request_id)
        deadline = time.monotonic() + timeout_ms / 1000.0
        while True:
            left = int((deadline - time.monotonic()) * 1000)
            if left <= 0:
                return rp.timeout_reply(request_id)
            got = client.xread({key: "0"}, count=1, block=min(left, _REPLY_POLL_MS))
            for _stream, entries in got or ():
                for _entry_id, fields in entries:
                    try:
                        client.delete(key)
                    except Exception:  # noqa: BLE001
                        pass
                    return rp.parse_reply(fields)

    def _ensure_backends(self, member_id: str, on_settled: Optional[Callable[[], None]] = None) -> int:
        """``ensure`` every endpoint the member's model declares. Returns how many were sent."""
        member = self.host.member(member_id)
        model = member.model
        if not member.running or model is None or not type(model).backends:
            return 0
        try:
            parameters = model.backend_parameters()
        except Exception as exc:  # noqa: BLE001
            self._publish_error(member_id, rp.E_FAILED, f"backend_parameters() raised {_describe(exc)}")
            return 0
        sent = 0
        for endpoint in type(model).backends:
            try:
                request = rp.backend_ensure(
                    self.graph, member_id, endpoint, parameters, sender=f"runner:{self.graph}"
                )
            except rp.ProtocolError as exc:
                self._publish_error(member_id, rp.E_BAD_REQUEST, f"ensure {endpoint}: {exc.detail}")
                continue

            def done(reply: rp.Reply, endpoint: str = endpoint) -> None:
                self._ensured(member_id, endpoint, reply)
                if on_settled is not None:
                    on_settled()

            self._backend_request(request, done)
            sent += 1
        return sent

    def _ensured(self, member_id: str, endpoint: str, reply: rp.Reply) -> None:
        if not self.host.bus.has_member(member_id):
            return
        member = self.host.member(member_id)
        if reply.ok and isinstance(reply.result, Mapping):
            uid = str(reply.result.get("unique_id") or "")
            self.backends.setdefault(member_id, {})[endpoint] = uid
            log.info(
                "Back-end %s for %s: %s (%s)",
                endpoint,
                member_id,
                uid,
                "launched" if reply.result.get("launched") else "kept",
            )
        else:
            detail = f"ensure {endpoint} was refused: {reply.error}: {reply.detail}"
            log.warning("%s: %s", member_id, detail)
            member.error = detail
            self.backends.get(member_id, {}).pop(endpoint, None)
            self._publish_error(member_id, reply.error or rp.E_FAILED, detail)
        self._member_changed(member_id)

    def _release_backends(self, member_id: str) -> None:
        self.backends.pop(member_id, None)
        request = rp.backend_release(self.graph, member_id, sender=f"runner:{self.graph}")

        def done(reply: rp.Reply) -> None:
            if not reply.ok:
                self._publish_error(
                    member_id if self.host.bus.has_member(member_id) else "",
                    reply.error or rp.E_FAILED,
                    f"release of {member_id}'s back-ends was refused: {reply.detail}",
                )

        self._backend_request(request, done)

    # --- requests -----------------------------------------------------------------

    def _start_reader(self) -> None:
        self._reader = threading.Thread(target=self._read_loop, name=f"runner-{self.graph}-requests", daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        import redis

        client = self._factory()
        streams = {stream: ">" for stream in self._streams}
        try:
            while not self._reader_stop.is_set():
                try:
                    batch = client.xreadgroup(
                        rp.RUNNER_GROUP, self.runner_id, streams, count=10, block=_READ_BLOCK_MS
                    )
                except redis.ResponseError as exc:
                    if "NOGROUP" in str(exc):
                        try:
                            for stream in self._streams:
                                try:
                                    client.xgroup_create(stream, rp.RUNNER_GROUP, id="$", mkstream=True)
                                except redis.ResponseError as inner:
                                    if "BUSYGROUP" not in str(inner):
                                        raise
                        except Exception:  # noqa: BLE001
                            self._reader_stop.wait(0.5)
                        continue
                    log.exception("Reading requests failed")
                    self._reader_stop.wait(0.5)
                    continue
                except Exception:  # noqa: BLE001 - Redis down: Liveness decides when to exit
                    self._reader_stop.wait(0.5)
                    continue
                for stream, entries in batch or ():
                    for entry_id, fields in entries:
                        if self._reader_stop.is_set():
                            return
                        self._receive(client, stream, entry_id, fields or {})
        finally:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass

    def _receive(self, client: Any, stream: str, entry_id: str, fields: Mapping[str, Any]) -> None:
        """Reader thread: parse and check the deadline; hand a live request to the loop."""
        family = self._streams.get(stream, "")
        try:
            request = rp.parse_request(fields, family)
        except rp.ProtocolError as exc:
            try:
                request_id = rp.check_request_id(fields.get("id"))
            except rp.ProtocolError:
                log.warning("Dropping %s %s with no usable id: %s", stream, entry_id, exc.detail)
            else:
                self._write_reply(client, rp.reply_error(request_id, exc.code, exc.detail))
            self._ack(client, stream, entry_id)
            return
        if request.graph != self.graph:
            self._write_reply(
                client,
                rp.reply_error(request.id, rp.E_BAD_REQUEST, f"request for {request.graph!r} on {stream}"),
            )
            self._ack(client, stream, entry_id)
            return
        try:
            now_ms = redis_now_ms(client)
            expired = rp.is_expired(entry_id, request.timeout_ms, now_ms)
        except Exception:  # noqa: BLE001
            expired = False
        if expired:
            log.warning("%s %s read after its deadline; not executed", request.family, request.op)
            self._write_reply(client, rp.reply_error(request.id, rp.E_EXPIRED, "read after its deadline; not executed"))
            self._ack(client, stream, entry_id)
            return
        self.scheduler.call_soon(self._serve_request, request, stream, entry_id)

    def _write_reply(self, client: Any, reply: rp.Reply) -> None:
        try:
            key = rp.reply_key(reply.id)
            pipe = client.pipeline()
            pipe.xadd(key, reply.fields())
            pipe.expire(key, rp.REPLY_TTL_SEC)
            pipe.execute()
        except Exception:  # noqa: BLE001
            log.exception("Could not write the reply to %s", reply.id)

    @staticmethod
    def _ack(client: Any, stream: str, entry_id: str) -> None:
        try:
            client.xack(stream, rp.RUNNER_GROUP, entry_id)
        except Exception as exc:  # noqa: BLE001
            log.warning("xack %s %s failed: %s", stream, entry_id, exc)

    def _respond(self, request: rp.Request, stream: str, entry_id: str, reply: rp.Reply) -> None:
        self._write_reply(self.redis, reply)
        self._ack(self.redis, stream, entry_id)

    def _serve_request(self, request: rp.Request, stream: str, entry_id: str) -> None:
        """Loop thread: run one request and reply (``reload`` replies when its back-ends settle)."""
        if request.family == rp.CONTROL and request.op == "reload" and not self._closing:
            self._reload(request, stream, entry_id)
            return
        try:
            if self._closing:
                raise RunnerError(rp.E_NOT_RUNNING, f"the runner for {self.graph!r} is stopping")
            if request.family == rp.CONTROL:
                result = self._control_stop(request, stream, entry_id)
                if result is None:
                    return  # replied and exiting
            elif request.family == rp.DESIGN:
                result = self._design(request)
            elif request.family == rp.ACTION:
                result = self._action(request)
            else:
                raise RunnerError(rp.E_BAD_REQUEST, f"unexpected family {request.family!r}")
            reply = rp.reply_ok(request.id, result)
        except RunnerError as exc:
            log.info("%s %s refused: %s %s", request.family, request.op, exc.code, exc.detail)
            reply = rp.reply_error(request.id, exc.code, exc.detail)
        except rp.ProtocolError as exc:
            reply = rp.reply_error(request.id, exc.code, exc.detail)
        except Exception as exc:  # noqa: BLE001
            log.exception("%s %s failed", request.family, request.op)
            reply = rp.reply_error(request.id, rp.E_FAILED, _describe(exc))
        self._respond(request, stream, entry_id, reply)

    # --- control ------------------------------------------------------------------

    def _control_stop(self, request: rp.Request, stream: str, entry_id: str) -> None:
        log.info("Stop requested for %s (%s)", self.graph, request.sender or "?")
        self._set_status(rp.GRAPH_STOPPING, request.sender or "")
        self._closing = True
        self._keep_states()
        self.host.stop()
        self.liveness.halt()
        keys = [rp.state_key(self.graph), rp.heartbeat_key(self.graph)]
        try:
            keys.extend(self.redis.scan_iter(match=self._member_pattern(), count=200))
            self.redis.delete(*keys)
        except Exception:  # noqa: BLE001
            log.warning("Could not delete the runner keys of %s", self.graph, exc_info=True)
        self._respond(request, stream, entry_id, rp.reply_ok(request.id, {}))
        self.exit_code = EXIT_OK
        self._arm_hard_exit(EXIT_OK)
        self.scheduler.stop()
        return None

    def _reload(self, request: rp.Request, stream: str, entry_id: str) -> None:
        log.info("Reload requested for %s", self.graph)
        self._set_status(rp.GRAPH_RELOADING, request.sender or "")
        before_started = {m.member_id for m in self.host.members() if m.started}
        failures = self.catalog.reload()
        for name, problem in failures.items():
            self._publish_error("", rp.E_FAILED, problem)
        errors = 0
        for member in self.host.members():
            entry = self.catalog.lookup(member.node_name)
            try:
                _member, cut = self.host.reload_member(member.member_id, entry.model)
            except Exception as exc:  # noqa: BLE001
                self._mark_error(member, f"reload failed: {_describe(exc)}")
                errors += 1
                continue
            self.opaque_connections.extend(cable.record() for cable in cut)
            if entry.failed:
                self._mark_error(member, entry.problem)
            elif entry.problem and not member.error:
                member.error = entry.problem
            if member.status == rp.MEMBER_ERROR:
                errors += 1
        self._reseat_opaque()
        self.host.start()
        for member in self.host.members():
            if member.started and member.member_id not in before_started:
                self.host.bus.replay_inputs(member.member_id)
            self._member_changed(member.member_id)
        self._publish_state()

        result = {"members": len(self.host.members()), "errors": errors}
        pending = [0]
        finished = [False]
        timer: list[Handle] = []

        def finish() -> None:
            if finished[0]:
                return
            finished[0] = True
            for handle in timer:
                handle.cancel()
            if not self._closing:
                self._set_status(rp.GRAPH_RUNNING, "")
            self._respond(request, stream, entry_id, rp.reply_ok(request.id, result))
            log.info("Reload of %s done: %s", self.graph, result)

        def settled() -> None:
            pending[0] -= 1
            if pending[0] <= 0:
                finish()

        for member in self.host.members():
            pending[0] += self._ensure_backends(member.member_id, settled)
        if pending[0] == 0:
            finish()
        else:
            timer.append(self.scheduler.call_later(self.reload_backend_wait, finish))

    def _reseat_opaque(self) -> None:
        kept: list[dict[str, Any]] = []
        for conn in self.opaque_connections:
            ends = (conn["src"]["member_id"], conn["dst"]["member_id"])
            if not all(self.host.bus.has_member(end) for end in ends):
                kept.append(conn)
                continue
            try:
                self.host.connect(self._seat(conn))
            except RunnerError:
                kept.append(conn)
        self.opaque_connections = kept

    # --- actions ------------------------------------------------------------------

    def _action(self, request: rp.Request) -> Any:
        body = request.body
        result = self.host.call(body["member_id"], body["action"], body.get("args"))
        try:
            return json_ready(result)
        except ValueError:
            return str(result)

    # --- design -------------------------------------------------------------------

    def _design(self, request: rp.Request) -> dict[str, Any]:
        handler = {
            "add_member": self._add_member,
            "remove_member": self._remove_member,
            "connect": self._connect,
            "disconnect": self._disconnect,
            "set_parameters": self._set_parameters,
            "place": self._place,
            "rename": self._rename,
            "save": self._save,
        }.get(request.op)
        if handler is None:
            raise RunnerError(rp.E_BAD_REQUEST, f"unknown design op {request.op!r}")
        changed = bool(handler(request.body))
        if changed or request.op == "save":
            if changed:
                self.rev += 1
            try:
                self._persist()
            except Exception as exc:  # noqa: BLE001
                detail = f"writing {self.path.name} failed: {_describe(exc)}"
                self._publish_error("", rp.E_FAILED, detail)
                if changed:
                    self._publish_design()
                raise RunnerError(
                    rp.E_FAILED, f"{request.op} was applied to the running graph, but {detail}"
                ) from exc
            if changed:
                self._publish_design()
        return {"rev": self.rev, "changed": changed}

    def _record(self, member_id: str) -> dict[str, Any]:
        record = self.document.members.get(member_id)
        if record is None or not self.host.bus.has_member(member_id):
            raise RunnerError(rp.E_UNKNOWN_MEMBER, f"no member {member_id!r} in graph {self.graph!r}")
        return record

    def _add_member(self, body: Mapping[str, Any]) -> bool:
        record = dict(body["member"])
        member_id = record["member_id"]
        if member_id in self.document.members:
            raise RunnerError(rp.E_CONFLICT, f"member {member_id} already exists")
        try:
            check_member_shape(self.path.name, member_id, record)
        except GraphError as exc:
            raise RunnerError(rp.E_BAD_REQUEST, str(exc)) from exc
        record.setdefault("type", TYPE_DISCRIMINATOR)
        member = self._build_member(record, start=True)
        record["parameters"] = member.parameters()
        self.document.members[member_id] = record
        self._ensure_backends(member_id)
        self._member_changed(member_id)
        return True

    def _remove_member(self, body: Mapping[str, Any]) -> bool:
        member_id = body["member_id"]
        self._record(member_id)
        member = self.host.member(member_id)
        had_backends = bool(member.model_cls is not None and member.model_cls.backends) or bool(
            self.backends.get(member_id)
        )
        forget = getattr(member.model, "forget", None)
        if callable(forget):
            try:
                forget()
            except Exception:  # noqa: BLE001
                log.warning("Member %s could not forget its state", member_id, exc_info=True)
        self.host.remove_member(member_id)
        del self.document.members[member_id]
        self.opaque_connections = [
            c
            for c in self.opaque_connections
            if member_id not in (c["src"]["member_id"], c["dst"]["member_id"])
        ]
        handle = self._flush_handles.pop(member_id, None)
        if handle is not None:
            handle.cancel()
        self._dirty.discard(member_id)
        self._last_write.pop(member_id, None)
        try:
            self.redis.delete(rp.member_key(self.graph, member_id), rp.kept_key(self.graph, member_id))
        except Exception:  # noqa: BLE001
            log.warning("Could not delete the member hash of %s", member_id, exc_info=True)
        if had_backends:
            self._release_backends(member_id)
        return True

    def _connect(self, body: Mapping[str, Any]) -> bool:
        conn = body["connection"]
        for end in (conn["src"]["member_id"], conn["dst"]["member_id"]):
            self._record(end)
        return self.host.connect(self._seat(conn))

    def _disconnect(self, body: Mapping[str, Any]) -> bool:
        conn = body["connection"]
        for end in (conn["src"]["member_id"], conn["dst"]["member_id"]):
            if end not in self.document.members:
                raise RunnerError(rp.E_UNKNOWN_MEMBER, f"no member {end!r} in graph {self.graph!r}")
        for index, kept in enumerate(self.opaque_connections):
            if kept == conn:
                del self.opaque_connections[index]
                return True
        if not all(self.host.bus.has_member(end) for end in (conn["src"]["member_id"], conn["dst"]["member_id"])):
            return False
        return self.host.disconnect(self._seat(conn))

    def _set_parameters(self, body: Mapping[str, Any]) -> bool:
        member_id = body["member_id"]
        record = self._record(member_id)
        member = self.host.member(member_id)
        values = dict(body["parameters"])
        if member.running:
            changed = self.host.set_parameters(member_id, values)
        else:
            # No model to check names against (``no_model`` or ``error``): keep
            # the raw graph strings, so the file and a later model get them.
            changed = self.host.set_raw_parameters(member_id, values)
        if not changed:
            return False
        record["parameters"] = member.parameters()
        model = member.model
        if model is not None and set(changed) & set(type(model).backend_parameter_names):
            # A back-end reads parameters only at launch: release, then ensure.
            self._release_backends(member_id)
            self._ensure_backends(member_id)
        self._member_changed(member_id)
        return True

    def _place(self, body: Mapping[str, Any]) -> bool:
        record = self._record(body["member_id"])
        before = json.dumps(record, sort_keys=True)
        record["position"] = list(body["position"])
        size = body.get("size")
        if size is not None:
            data = dict(record.get("data") or {})
            data["width"], data["height"] = float(size[0]), float(size[1])
            record["data"] = data
        return json.dumps(record, sort_keys=True) != before

    def _rename(self, body: Mapping[str, Any]) -> bool:
        record = self._record(body["member_id"])
        label = " ".join(str(body["nickname"]).split())
        if record.get("nickname") == label:
            return False
        record["nickname"] = label
        return True

    def _save(self, _body: Mapping[str, Any]) -> bool:
        changed = False
        for member in self.host.members():
            record = self.document.members.get(member.member_id)
            if record is None:
                continue
            values = member.parameters()
            if dict(record.get("parameters") or {}) != values:
                record["parameters"] = values
                changed = True
        return changed
