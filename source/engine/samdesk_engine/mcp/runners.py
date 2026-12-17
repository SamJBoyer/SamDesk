"""MCP's client of the graph runners (``source/contracts/redis/runner.md``).

Every graph-scoped tool talks to the graph's runner over Redis, by graph name,
and waits for the reply: the ``lifecycle``, ``design`` and ``action`` families
through ``samdesk_contracts.runner.requester.send_request``, and the published
state through ``RUNNER:STATE:<graph>`` and ``RUNNER:MEMBER:<graph>:<id>``. None
of it touches Dear PyGui or the canvas, so all of it runs on an MCP worker
thread. ``send_request`` blocks up to the request's timeout: never call these
from the frame thread.

A reply that is not ``ok`` becomes a :class:`ToolError` whose text names what
was asked, the protocol's own ``detail`` (written for the model that asked),
and what to do next.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Mapping, Optional

from samdesk_contracts.runner import protocol as rp
from samdesk_contracts.runner.requester import send_request

from samdesk_engine.mcp.errors import ToolError

SENDER = "mcp"
START_WAIT_SEC = 30.0
REV_WAIT_SEC = 3.0
POLL_SEC = 0.1


class RunnerClient:
    """Synchronous requests to, and reads of, the graph runners. Thread-safe."""

    def __init__(self, connect: Optional[Callable[[], Any]] = None) -> None:
        self._connect = connect
        self._client: Any = None
        self._lock = threading.Lock()

    # --- plumbing ---

    @property
    def redis(self) -> Any:
        """One shared redis-py client (its pool serves every worker thread)."""
        with self._lock:
            if self._client is None:
                connect = self._connect
                if connect is None:
                    from samdesk_contracts.supervisor_client import redis_connect as connect
                try:
                    self._client = connect()
                except Exception as exc:  # noqa: BLE001
                    raise ToolError(f"Redis is not reachable, so no graph runner can be asked ({exc}).") from exc
            return self._client

    def _redis_call(self, fn: Callable[[Any], Any]) -> Any:
        try:
            return fn(self.redis)
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ToolError(f"Redis is not reachable ({type(exc).__name__}: {exc}); nothing was read or sent.") from exc

    @staticmethod
    def check_graph(name: Any) -> str:
        try:
            return rp.check_graph(name)
        except rp.ProtocolError as exc:
            raise ToolError(
                f"{exc.detail}: a graph name is the file stem in the graphs home, such as 'bug-intake'. "
                "Call list_graphs for the names."
            ) from exc

    # --- who runs ---

    def heartbeats(self) -> dict[str, rp.Heartbeat]:
        """Every graph with a live heartbeat, by name."""

        def read(client: Any) -> dict[str, rp.Heartbeat]:
            out: dict[str, rp.Heartbeat] = {}
            for key in client.scan_iter(match=f"{rp.PREFIX}HB:*", count=100):
                graph = str(key)[len(f"{rp.PREFIX}HB:") :]
                fields = client.hgetall(key)
                if not fields:
                    continue
                try:
                    out[graph] = rp.parse_heartbeat(fields)
                except rp.ProtocolError:
                    continue
            return out

        return self._redis_call(read)

    def running_graphs(self) -> dict[str, str]:
        """Graph name -> the runner's status, for every graph whose runner beats."""
        return {graph: beat.status for graph, beat in sorted(self.heartbeats().items())}

    def not_responding(self) -> list[str]:
        """Graphs in the running set (``RUNNER:GRAPHS``) with no heartbeat."""
        beating = set(self.heartbeats())
        listed = self._redis_call(lambda c: set(c.smembers(rp.GRAPHS_KEY) or ()))
        return sorted(listed - beating)

    def running_text(self) -> str:
        running = self.running_graphs()
        if not running:
            return "No graph is running."
        return "Running graphs: " + ", ".join(
            name if status == rp.GRAPH_RUNNING else f"{name} ({status})" for name, status in running.items()
        ) + "."

    def require_running(self, graph: Any) -> str:
        """The graph name when its runner is up; else a refusal that lists the running graphs."""
        name = self.check_graph(graph)
        beat = self._redis_call(lambda c: c.hgetall(rp.heartbeat_key(name)))
        if not beat:
            raise ToolError(
                f"No graph runner is running for {name!r}. {self.running_text()} "
                "open_graph starts a saved graph, new_graph creates one; list_graphs shows every graph file."
            )
        status = str(beat.get("status") or "")
        if status != rp.GRAPH_RUNNING:
            raise ToolError(
                f"The runner for {name!r} is {status or 'not ready'}, not running yet. Wait a moment and call again."
            )
        return name

    # --- requests ---

    def ask(self, request: rp.Request, what: str) -> Any:
        """Send ``request``, wait for the reply, return its ``result``. A refusal is a ToolError."""
        reply = send_request(self.redis, request)
        if reply.ok:
            return reply.result
        raise ToolError(self._explain(request, reply, what))

    @staticmethod
    def _explain(request: rp.Request, reply: rp.Reply, what: str) -> str:
        graph = request.graph
        code, detail = reply.error, reply.detail
        if code == rp.E_TIMEOUT:
            return (
                f"The runner for {graph!r} did not answer {what} in time, so the outcome is unknown. "
                "Read it back (get_graph, read_node) before trying again; never repeat call_action blindly."
            )
        if code == rp.E_REDIS_DOWN:
            return f"{what} was not confirmed: {detail}"
        if code in (rp.E_NOT_RUNNING, rp.E_UNKNOWN_GRAPH):
            return f"{what} failed ({code}): {detail}"
        return f"{what} was refused ({code}): {detail}"

    def design(self, request: rp.Request, what: str) -> dict[str, Any]:
        """A design command: the runner's ``{"rev", "changed"}``."""
        result = self.ask(request, what)
        return dict(result) if isinstance(result, Mapping) else {}

    def action(self, graph: str, member_id: str, action: str, args: Optional[Mapping[str, Any]]) -> Any:
        try:
            request = rp.action_call(graph, member_id, action, args, sender=SENDER)
        except rp.ProtocolError as exc:
            raise ToolError(f"{action} could not be sent: {exc.detail}") from exc
        return self.ask(request, f"{action} on {member_id}")

    def build(self, builder: Callable[..., rp.Request], graph: str, *args: Any, **kw: Any) -> rp.Request:
        """A design/lifecycle request, with a bad field as a ToolError (the model's text)."""
        try:
            return builder(graph, *args, sender=SENDER, **kw)
        except rp.ProtocolError as exc:
            raise ToolError(exc.detail) from exc

    # --- published state ---

    def state(self, graph: str, *, at_least: int = -1) -> rp.GraphSnapshot:
        """``RUNNER:STATE``; with ``at_least``, waits briefly for that design revision."""
        deadline = time.monotonic() + REV_WAIT_SEC
        while True:
            fields = self._redis_call(lambda c: c.hgetall(rp.state_key(graph)))
            if fields:
                try:
                    snapshot = rp.parse_graph_snapshot(fields)
                except rp.ProtocolError as exc:
                    raise ToolError(f"The state of {graph!r} is unreadable: {exc.detail}") from exc
                if snapshot.rev >= at_least or time.monotonic() >= deadline:
                    return snapshot
            elif time.monotonic() >= deadline:
                raise ToolError(f"The runner for {graph!r} has published no state. {self.running_text()}")
            time.sleep(POLL_SEC)

    def members(self, graph: str, member_ids: list[str]) -> dict[str, rp.MemberSnapshot]:
        """The published snapshot of each member that has one."""
        if not member_ids:
            return {}

        def read(client: Any) -> list[Any]:
            pipe = client.pipeline()
            for member_id in member_ids:
                pipe.hgetall(rp.member_key(graph, member_id))
            return pipe.execute()

        out: dict[str, rp.MemberSnapshot] = {}
        for member_id, fields in zip(member_ids, self._redis_call(read)):
            if not fields:
                continue
            try:
                out[member_id] = rp.parse_member_snapshot(fields)
            except rp.ProtocolError:
                continue
        return out

    def member(self, graph: str, member_id: str) -> Optional[rp.MemberSnapshot]:
        return self.members(graph, [member_id]).get(member_id)

    def backends_alive(self, unique_ids: list[str]) -> Optional[dict[str, bool]]:
        """Which back-end processes beat (``NODEHB``); None when Redis cannot say."""
        if not unique_ids:
            return {}
        from samdesk_contracts.node_runtime import heartbeat_key, is_reported_node_alive
        from samdesk_contracts.supervisor_client import running_nodes_key

        try:
            client = self.redis
            pipe = client.pipeline()
            for uid in unique_ids:
                pipe.exists(heartbeat_key(uid))
                pipe.hgetall(running_nodes_key(uid))
            rows = pipe.execute()
            out: dict[str, bool] = {}
            for index, uid in enumerate(unique_ids):
                beating, registry = rows[2 * index], rows[2 * index + 1]
                # The same test ``supervisor_status`` applies: a heartbeat, or a
                # registry row whose process is alive.
                out[uid] = bool(beating) or bool(registry and is_reported_node_alive(registry, client))
            return out
        except Exception:  # noqa: BLE001 - a status read never fails the tool
            return None

    # --- lifecycle ---

    def start(self, graph: str, *, create: bool) -> dict[str, Any]:
        """``lifecycle start``, then wait until the heartbeat says ``running``."""
        request = self.build(rp.lifecycle_start, graph, create=create)
        result = self.ask(request, f"starting {graph!r}")
        deadline = time.monotonic() + START_WAIT_SEC
        while True:
            beat = self._redis_call(lambda c: c.hgetall(rp.heartbeat_key(graph)))
            have = self._redis_call(lambda c: c.exists(rp.state_key(graph)))
            if beat.get("status") == rp.GRAPH_RUNNING and have:
                return dict(result) if isinstance(result, Mapping) else {}
            if beat.get("status") == rp.GRAPH_FAILED or time.monotonic() >= deadline:
                raise ToolError(
                    f"The runner for {graph!r} was started but is not running "
                    f"(status {beat.get('status') or 'no heartbeat'}). get_logs node='runner-{graph}' says why."
                )
            time.sleep(POLL_SEC)

    def stop(self, graph: str) -> dict[str, Any]:
        result = self.ask(self.build(rp.lifecycle_stop, graph), f"stopping {graph!r}")
        return dict(result) if isinstance(result, Mapping) else {}
