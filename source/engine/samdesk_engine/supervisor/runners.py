"""Graph runners: the Supervisor's second process type, keyed by graph name.

``source/contracts/redis/runner.md`` is the protocol. ``RunnerManager`` holds
the runner table and the back-ends runners asked for; ``runner_server.py``
feeds it ``RUNNER:LIFECYCLE`` and ``RUNNER:BACKEND`` requests and calls
``monitor_once`` on a timer.

- A runner is ``python -m samdesk_runtime.runner --graph <graph>`` (the
  command is injectable: ``command(graph) -> argv``), started with the same
  Job Object / process-group tree and log banners as a back-end
  (``process_registry.launch_process``). Env: ``SAMDESK_RUNNER_ID`` (fresh
  ``uuid4().hex`` per process), ``SAMDESK_GRAPH``, ``REDIS_URL``,
  ``SAMDESK_LOG_PATH`` (``output/logs/<session>/runner-<graph>.md``) and
  ``SAMDESK_GRAPHS_ROOT`` (where the Supervisor found the graph file).
- Alive means: the process runs, and once ``heartbeat_grace`` has passed
  since the spawn, ``RUNNER:HB:<graph>`` exists with this ``runner_id``.
- Crash (process exit, or heartbeat gone while the process hangs): the tree is
  killed, the dead runner's heartbeat deleted, and a new runner started after
  a backoff. Its member hashes are kept for the next runner's ``restore``.
  After ``RestartPolicy.max_restarts`` consecutive crashes the graph is
  ``failed``: no more restarts, still in the running set, back-ends kept.
- Back-ends follow the running set, not the runner process: a crash keeps
  them, lifecycle ``stop`` stops them, Engine shutdown stops every one
  (``ExecutionEngine.close``).

Nothing here imports Dear PyGui or the rest of the Engine.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from samdesk_contracts.log_session import attach_log_session, session_log_path
from samdesk_contracts.node_runtime import ENV_LOG_PATH
from samdesk_contracts.parameters import parameters_to_json
from samdesk_contracts.paths import resolve_source_root
from samdesk_contracts.runner import protocol as rp
from samdesk_contracts.wire import work as work_wire

from samdesk_engine.supervisor.executor import ExecutionEngine, NodeKillError, NodeLaunchError
from samdesk_engine.supervisor.process_registry import (
    ManagedProcess,
    launch_process,
    stop_process_tree,
)
from samdesk_engine.supervisor.running_set import (
    ENV_GRAPHS_ROOT,
    RunningSet,
    default_graphs_dir,
    default_running_file,
    graph_file,
)

log = logging.getLogger("samdesk.supervisor")

RUNNER_MODULE = "samdesk_runtime.runner"
# A runner gets this long to exit by itself after control ``stop`` before its
# tree is killed (then the usual taskkill / SIGTERM grace applies).
RUNNER_STOP_GRACE_SEC = 5.0
# A new runner has this long to write its first heartbeat.
RUNNER_HEARTBEAT_GRACE_SEC = float(rp.RUNNER_HEARTBEAT_TTL_SEC)
# Supervisor-only status for a crashed runner waiting out its backoff. Never
# written to a ``RUNNER:*`` key (``GRAPH_STATUSES`` does not have it).
RESTARTING = "restarting"
# Longest single blocking read while waiting for a reply (below the client's
# socket timeout).
_REPLY_POLL_MS = 1000


def default_runner_command(graph: str) -> list[str]:
    """``python -m samdesk_runtime.runner --graph <graph>`` (runner.md, Lifecycle)."""
    return [sys.executable, "-m", RUNNER_MODULE, "--graph", graph]


def runner_log_name(graph: str) -> str:
    return f"runner-{graph}"


@dataclass(frozen=True)
class RestartPolicy:
    """What happens after a runner crash.

    The ``n``-th consecutive crash waits ``backoff_base * 2**(n-1)`` seconds
    (at most ``backoff_max``) and starts a new runner, up to ``max_restarts``
    restarts; the next crash marks the graph ``failed``. A runner that ran for
    ``stable_seconds`` before crashing starts the count again at one.
    """

    backoff_base: float = 1.0
    backoff_max: float = 30.0
    max_restarts: int = 5
    stable_seconds: float = 60.0

    def delay(self, crashes: int) -> float:
        return min(self.backoff_max, self.backoff_base * (2 ** max(0, crashes - 1)))


class RequestFailed(Exception):
    """A refusal with a protocol error code (``rp.ERROR_CODES``)."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass
class RunnerEntry:
    graph: str
    process: Optional[ManagedProcess] = None
    runner_id: str = ""
    state: str = rp.GRAPH_STARTING
    spawned_mono: float = 0.0
    spawned_at: str = ""
    crashes: int = 0
    restarts: int = 0
    restart_at: Optional[float] = None
    detail: str = ""
    log_path: str = ""
    last_beat: dict[str, str] = field(default_factory=dict)

    @property
    def alive(self) -> bool:
        return self.process is not None and self.process.alive


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _glob_escape(text: str) -> str:
    return "".join("\\" + ch if ch in "*?[]\\" else ch for ch in text)


def write_empty_graph(path: Path) -> None:
    """An empty graph in the graph-file format, written atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"members": {}, "connections": []}, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def redis_now_ms(client) -> int:
    """Redis ``TIME`` in milliseconds: every deadline is on the Redis clock."""
    seconds, micros = client.time()
    return int(seconds) * 1000 + int(micros) // 1000


class RunnerManager:
    """The runner table, the running set, and runner-owned back-ends."""

    def __init__(
        self,
        client,
        engine: ExecutionEngine,
        *,
        redis_url: str,
        graphs_dir: Optional[Path] = None,
        running_file: Optional[Path] = None,
        command: Optional[Callable[[str], Sequence[str]]] = None,
        policy: Optional[RestartPolicy] = None,
        stop_grace: Optional[float] = None,
        heartbeat_grace: Optional[float] = None,
    ) -> None:
        self.client = client
        self.engine = engine
        self.redis_url = redis_url
        self.graphs_dir = Path(graphs_dir) if graphs_dir else default_graphs_dir()
        self.running = RunningSet(
            Path(running_file) if running_file else default_running_file(self.graphs_dir)
        )
        self.command = command or default_runner_command
        self.policy = policy or RestartPolicy()
        self.stop_grace = RUNNER_STOP_GRACE_SEC if stop_grace is None else stop_grace
        self.heartbeat_grace = (
            RUNNER_HEARTBEAT_GRACE_SEC if heartbeat_grace is None else heartbeat_grace
        )
        self._lock = threading.RLock()
        self._runners: dict[str, RunnerEntry] = {}
        # graph -> {(member_id, endpoint): unique_id}
        self._backends: dict[str, dict[tuple[str, str], str]] = {}
        self._closed = False

    # --- boot and shutdown --------------------------------------------------

    def boot(self) -> list[str]:
        """Read the running set, mirror it to ``RUNNER:GRAPHS``, start each graph."""
        names = self.running.load()
        try:
            pipe = self.client.pipeline()
            pipe.delete(rp.GRAPHS_KEY)
            if names:
                pipe.sadd(rp.GRAPHS_KEY, *names)
            pipe.execute()
        except Exception:
            log.exception("Could not mirror the running set to %s", rp.GRAPHS_KEY)
        if names:
            log.info("Running set (%s): %s", self.running.path, ", ".join(names))
        with self._lock:
            for graph in names:
                if self._closed:
                    break
                entry = self._runners.setdefault(graph, RunnerEntry(graph))
                if not graph_file(self.graphs_dir, graph).is_file():
                    self._give_up(entry, f"graph file {graph}.json is missing from {self.graphs_dir}")
                    continue
                try:
                    self._spawn(entry)
                except RequestFailed as exc:
                    self._give_up(entry, exc.detail)
        return names

    def close(self) -> None:
        """Engine shutdown: stop every runner and drop the runner keys and
        ``RUNNER:GRAPHS``. The running set file is kept (it is what the next
        boot starts). Back-ends are the caller's (``ExecutionEngine.close``)."""
        with self._lock:
            self._closed = True
            entries = list(self._runners.values())
            self._runners.clear()
            self._backends.clear()
        live = [e for e in entries if e.alive]
        for entry in live:
            self._send_control_stop(entry.graph)
        deadline = time.monotonic() + self.stop_grace
        while time.monotonic() < deadline and any(e.alive for e in live):
            time.sleep(0.05)
        for entry in entries:
            if entry.process is not None:
                self._kill(entry, "Engine shutdown")
        for entry in entries:
            self._delete_runner_keys(entry.graph)
        try:
            self.client.delete(rp.GRAPHS_KEY)
        except Exception:
            log.warning("Could not delete %s", rp.GRAPHS_KEY, exc_info=True)
        if entries:
            log.info("Stopped %d graph runner(s)", len(entries))

    def kill_processes(self) -> None:
        """Lock lost: another Engine owns this Redis now. Kill our runner
        trees and write nothing to Redis."""
        with self._lock:
            self._closed = True
            entries = list(self._runners.values())
            self._runners.clear()
            self._backends.clear()
        for entry in entries:
            if entry.process is not None:
                self._kill(entry, "Supervisor lock lost")

    # --- lifecycle ----------------------------------------------------------

    def start(self, graph: str, create: bool = False) -> dict[str, Any]:
        path = graph_file(self.graphs_dir, graph)
        if not path.is_file():
            if not create:
                raise RequestFailed(
                    rp.E_UNKNOWN_GRAPH,
                    f"no graph file {path.name} in {self.graphs_dir}; send create=true "
                    "to start a new empty graph",
                )
            write_empty_graph(path)
            log.info("Created empty graph %s", path)
            # A new file under an old name must not inherit what the old one kept.
            self._delete_kept_keys(graph)
        with self._lock:
            self._check_open()
            self.running.add(graph)
            self.client.sadd(rp.GRAPHS_KEY, graph)
            entry = self._runners.get(graph)
            if entry is not None and entry.alive:
                return {"runner_id": entry.runner_id, "pid": entry.process.pid, "started": False}
            if entry is None:
                entry = self._runners[graph] = RunnerEntry(graph)
            # A human asked: a failed or backing-off graph starts now, count reset.
            entry.crashes = 0
            self._spawn(entry)
            return {"runner_id": entry.runner_id, "pid": entry.process.pid, "started": True}

    def stop(self, graph: str, forget: bool = False) -> dict[str, Any]:
        with self._lock:
            self.running.remove(graph)
            try:
                self.client.srem(rp.GRAPHS_KEY, graph)
            except Exception:
                log.warning("Could not remove %s from %s", graph, rp.GRAPHS_KEY, exc_info=True)
            entry = self._runners.pop(graph, None)
            owned = self._backends.pop(graph, {})
        was_running = entry is not None and entry.alive
        if entry is not None and entry.process is not None:
            if entry.alive:
                self._send_control_stop(graph)
                deadline = time.monotonic() + self.stop_grace
                while time.monotonic() < deadline and entry.alive:
                    time.sleep(0.05)
            self._kill(entry, "lifecycle stop")
        self._delete_runner_keys(graph)
        if forget:
            self._delete_kept_keys(graph)
        stopped = self._stop_backends(owned)
        log.info(
            "Stopped graph %s (runner %s, %d back-end(s))",
            graph,
            "was running" if was_running else "was not running",
            stopped,
        )
        return {"stopped": was_running}

    def reload(self, graph: str, *, deadline_ms: int, now_ms: int) -> Any:
        with self._lock:
            entry = self._runners.get(graph)
            alive = entry is not None and entry.alive
        if not alive:
            raise RequestFailed(rp.E_NOT_RUNNING, f"graph {graph!r} has no live runner")
        timeout = max(1, min(rp.DEFAULT_TIMEOUT_MS[rp.CONTROL], deadline_ms - now_ms))
        control = rp.control_reload(graph, timeout_ms=timeout, sender="supervisor")
        self.client.xadd(
            control.stream, control.fields(), maxlen=rp.STREAM_MAXLEN, approximate=True
        )
        reply = self.await_reply(control.id, timeout)
        if reply is None:
            raise RequestFailed(
                rp.E_FAILED,
                f"the runner for {graph!r} did not answer reload within {timeout} ms; "
                "the outcome is unknown",
            )
        if not reply.ok:
            code = reply.error if reply.error not in (rp.E_TIMEOUT, rp.E_REDIS_DOWN) else rp.E_FAILED
            raise RequestFailed(code, reply.detail)
        return reply.result

    def await_reply(self, request_id: str, timeout_ms: int) -> Optional[rp.Reply]:
        """Read ``RUNNER:REPLY:<id>`` from ``0`` until ``timeout_ms``; delete it."""
        key = rp.reply_key(request_id)
        deadline = time.monotonic() + timeout_ms / 1000.0
        while True:
            left_ms = int((deadline - time.monotonic()) * 1000)
            if left_ms <= 0:
                return None
            got = self.client.xread({key: "0"}, count=1, block=min(left_ms, _REPLY_POLL_MS))
            for _stream, entries in got or ():
                for _entry_id, fields in entries:
                    try:
                        self.client.delete(key)
                    except Exception:
                        pass
                    return rp.parse_reply(fields)

    # --- back-ends ----------------------------------------------------------

    def ensure_backend(
        self, graph: str, member_id: str, endpoint: str, parameters: dict[str, str]
    ) -> dict[str, Any]:
        params = dict(parameters)
        if params.setdefault("MEMBER_ID", member_id) != member_id:
            raise RequestFailed(
                rp.E_BAD_REQUEST,
                f"parameters MEMBER_ID {params['MEMBER_ID']!r} is not member_id {member_id!r}",
            )
        with self._lock:
            self._check_open()
            if graph not in self.running:
                raise RequestFailed(
                    rp.E_UNKNOWN_GRAPH, f"graph {graph!r} is not in the running set"
                )
            for other, owned in self._backends.items():
                if other == graph:
                    continue
                for (member, held_endpoint), uid in owned.items():
                    if member == member_id and self.engine.is_running(uid):
                        raise RequestFailed(
                            rp.E_CONFLICT,
                            f"member {member_id} is held by graph {other!r} "
                            f"({held_endpoint} {uid}). Graphs copied with save-as share "
                            "member ids and so WORK channels; they cannot run at once.",
                        )
            try:
                uid, launched = self.engine.ensure(endpoint, parameters=parameters_to_json(params))
            except NodeLaunchError as exc:
                raise RequestFailed(rp.E_FAILED, str(exc)) from exc
            self._backends.setdefault(graph, {})[(member_id, endpoint)] = uid
        return {"unique_id": uid, "launched": launched}

    def release_backend(self, graph: str, member_id: str) -> dict[str, Any]:
        with self._lock:
            owned = self._backends.get(graph, {})
            stopped = 0
            for key in [k for k in owned if k[0] == member_id]:
                uid = owned.pop(key)
                if self._kill_backend(key[1], uid):
                    stopped += 1
        return {"stopped": stopped}

    def _kill_backend(self, endpoint: str, uid: str) -> bool:
        if not self.engine.is_running(uid):
            return False
        try:
            self.engine.kill(endpoint, uid)
        except NodeKillError as exc:
            log.warning("Could not stop %s %s: %s", endpoint, uid, exc)
            return False
        return True

    def _stop_backends(self, owned: dict[tuple[str, str], str]) -> int:
        with self._lock:
            return sum(1 for (_m, ep), uid in owned.items() if self._kill_backend(ep, uid))

    # --- monitor ------------------------------------------------------------

    def monitor_once(self) -> None:
        """One pass: notice exits and lost heartbeats, start due restarts."""
        now = time.monotonic()
        with self._lock:
            if self._closed:
                return
            for graph, entry in list(self._runners.items()):
                if entry.state == rp.GRAPH_FAILED:
                    continue
                if entry.process is not None:
                    code = entry.process.process.poll()
                    if code is not None:
                        self._crashed(entry, f"exited with code {code}", now)
                        continue
                    beat = self._read_heartbeat(graph)
                    if beat is None:
                        continue  # Redis unreachable: never kill on that alone
                    if beat.get("runner_id") == entry.runner_id:
                        entry.last_beat = beat
                        if beat.get("status") in rp.GRAPH_STATUSES:
                            entry.state = beat["status"]
                    elif now - entry.spawned_mono >= self.heartbeat_grace:
                        self._crashed(
                            entry,
                            f"no heartbeat for {self.heartbeat_grace:.0f} s while the "
                            "process still runs (hung)",
                            now,
                        )
                    continue
                if entry.restart_at is not None and now >= entry.restart_at:
                    if graph not in self.running:
                        self._runners.pop(graph, None)
                        continue
                    try:
                        self._spawn(entry)
                        entry.restarts += 1
                    except RequestFailed as exc:
                        self._crashed(entry, exc.detail, now)

    def _crashed(self, entry: RunnerEntry, why: str, now: float) -> None:
        graph, runner_id = entry.graph, entry.runner_id
        uptime = now - entry.spawned_mono
        if entry.process is not None:
            entry.process.append_log_note(f"--- runner {runner_id} crashed: {why} ---")
            self._kill(entry, why)
        self._delete_heartbeat_of(graph, runner_id)
        entry.crashes = 1 if uptime >= self.policy.stable_seconds else entry.crashes + 1
        entry.detail = why
        entry.last_beat = {}
        if entry.crashes > self.policy.max_restarts:
            self._give_up(
                entry,
                f"runner crashed {entry.crashes} times in a row (last: {why}); "
                "not restarting. Its back-ends are kept; send lifecycle start to retry.",
            )
            return
        delay = self.policy.delay(entry.crashes)
        entry.state = RESTARTING
        entry.restart_at = now + delay
        log.warning(
            "Runner for graph %s (runner_id=%s) %s; restart %d of %d in %.1f s",
            graph,
            runner_id,
            why,
            entry.crashes,
            self.policy.max_restarts,
            delay,
        )

    def _give_up(self, entry: RunnerEntry, detail: str) -> None:
        entry.state = rp.GRAPH_FAILED
        entry.restart_at = None
        entry.detail = detail
        log.error("Graph %s failed: %s", entry.graph, detail)
        try:
            self.client.xadd(
                rp.events_stream(entry.graph),
                rp.status_event(entry.graph, rp.GRAPH_FAILED, detail),
                maxlen=rp.EVENTS_MAXLEN,
                approximate=True,
            )
            key = rp.state_key(entry.graph)
            if self.client.exists(key):
                self.client.hset(key, "status", rp.GRAPH_FAILED)
        except Exception:
            log.warning("Could not publish failed status for %s", entry.graph, exc_info=True)

    # --- status -------------------------------------------------------------

    def status(self) -> list[dict[str, Any]]:
        """One row per graph in the running set or the table, for supervisor_status."""
        with self._lock:
            names = set(self.running.names()) | set(self._runners)
            rows = []
            now_mono = time.monotonic()
            now = _utc_now()
            for graph in sorted(names):
                entry = self._runners.get(graph)
                beat = dict(entry.last_beat) if entry is not None else {}
                age = None
                if beat.get("beat_at"):
                    try:
                        at = datetime.fromisoformat(beat["beat_at"])
                        if at.tzinfo is None:
                            at = at.replace(tzinfo=timezone.utc)
                        age = max(0.0, round((now - at).total_seconds(), 1))
                    except ValueError:
                        pass
                alive = bool(entry is not None and entry.alive)
                backends = [
                    {
                        "member_id": member,
                        "endpoint": endpoint,
                        "unique_id": uid,
                        "alive": self.engine.is_running(uid),
                    }
                    for (member, endpoint), uid in sorted(self._backends.get(graph, {}).items())
                ]
                rows.append(
                    {
                        "graph": graph,
                        "in_running_set": graph in self.running,
                        "status": entry.state if entry is not None else "not started",
                        "runner_id": entry.runner_id if entry is not None else "",
                        "pid": entry.process.pid if alive else None,
                        "alive": alive,
                        "uptime_seconds": (
                            int(now_mono - entry.spawned_mono) if alive else None
                        ),
                        "heartbeat_age_seconds": age,
                        "restarts": entry.restarts if entry is not None else 0,
                        "crashes": entry.crashes if entry is not None else 0,
                        "detail": entry.detail if entry is not None else "",
                        "log_path": entry.log_path if entry is not None else "",
                        "backends": backends,
                    }
                )
        return rows

    # --- internals ----------------------------------------------------------

    def _check_open(self) -> None:
        if self._closed:
            raise RequestFailed(rp.E_FAILED, "the Supervisor is stopping")

    def _spawn(self, entry: RunnerEntry) -> None:
        """Start a runner for ``entry.graph``. Caller holds the lock."""
        graph = entry.graph
        runner_id = uuid.uuid4().hex
        attach_log_session()
        log_path = session_log_path(runner_log_name(graph))
        from samdesk_contracts.discovery import apply_import_path

        apply_import_path()
        env = dict(os.environ)
        env[rp.ENV_RUNNER_ID] = runner_id
        env[rp.ENV_GRAPH] = graph
        env["REDIS_URL"] = self.redis_url
        env[ENV_LOG_PATH] = str(log_path)
        env[ENV_GRAPHS_ROOT] = str(self.graphs_dir)
        command = list(self.command(graph))
        try:
            process = launch_process(
                command,
                name=runner_log_name(graph),
                unique_id=runner_id,
                env=env,
                log_path=log_path,
                cwd=str(resolve_source_root()),
            )
        except Exception as exc:
            raise RequestFailed(rp.E_FAILED, f"could not start the runner for {graph!r}: {exc}") from exc
        entry.process = process
        entry.runner_id = runner_id
        entry.state = rp.GRAPH_STARTING
        entry.spawned_mono = time.monotonic()
        entry.spawned_at = _utc_now().isoformat()
        entry.restart_at = None
        entry.log_path = str(log_path)
        entry.last_beat = {}
        log.info(
            "Started runner for graph %s runner_id=%s pid=%s log=%s argv=%s",
            graph,
            runner_id,
            process.pid,
            log_path,
            command,
        )

    def _kill(self, entry: RunnerEntry, why: str) -> None:
        process, entry.process = entry.process, None
        if process is None:
            return
        try:
            stop_process_tree(process)
        except Exception:
            log.exception("Could not stop the runner tree for %s", entry.graph)
        log.info(
            "Runner for graph %s runner_id=%s pid=%s gone (%s)",
            entry.graph,
            entry.runner_id,
            process.pid,
            why,
        )

    def _send_control_stop(self, graph: str) -> None:
        try:
            request = rp.control_stop(graph, sender="supervisor")
            self.client.xadd(
                request.stream, request.fields(), maxlen=rp.STREAM_MAXLEN, approximate=True
            )
        except Exception:
            log.warning("Could not send control stop to %s", graph, exc_info=True)

    def _read_heartbeat(self, graph: str) -> Optional[dict[str, str]]:
        try:
            return dict(self.client.hgetall(rp.heartbeat_key(graph)) or {})
        except Exception:
            return None

    def _delete_heartbeat_of(self, graph: str, runner_id: str) -> None:
        key = rp.heartbeat_key(graph)
        try:
            if self.client.hget(key, "runner_id") in (runner_id, None):
                self.client.delete(key)
        except Exception:
            log.warning("Could not delete %s", key, exc_info=True)

    def _delete_kept_keys(self, graph: str) -> None:
        """``RUNNER:KEPT`` snapshots of ``graph`` (its file is being deleted)."""
        try:
            keys = list(self.client.scan_iter(match=f"RUNNER:KEPT:{_glob_escape(graph)}:*", count=200))
            if keys:
                self.client.delete(*keys)
            work_wire.release_holds(self.client, graph)
        except Exception:
            log.warning("Could not delete the kept state of %s", graph, exc_info=True)

    def _delete_runner_keys(self, graph: str) -> None:
        """``RUNNER:HB``, ``RUNNER:STATE`` and every ``RUNNER:MEMBER`` of ``graph``
        (a stopped runner does this itself; this is the backstop for one that
        was killed)."""
        try:
            keys = [rp.heartbeat_key(graph), rp.state_key(graph)]
            pattern = f"RUNNER:MEMBER:{_glob_escape(graph)}:*"
            keys.extend(self.client.scan_iter(match=pattern, count=200))
            self.client.delete(*keys)
        except Exception:
            log.warning("Could not delete the runner keys of %s", graph, exc_info=True)
