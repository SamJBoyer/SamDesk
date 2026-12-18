"""Fixtures for the agent-piloted integration suite.

Harness behavior is in ``docs/robots/ROBOTS.md`` (Tests).

Discovery imports nodes from this worktree. These source directories stay at
the front of ``sys.path`` so collection still resolves this checkout when an
older editable install is on the interpreter's path.
"""

from __future__ import annotations

import contextlib

import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlparse

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "source"

sys.path[:0] = [
    str(SOURCE / part)
    for part in (
        "contracts",
        "runtime",
        "ui",
        "engine",
        "canvas",
        "nodes/IssueSelector",
        "nodes/MergeResolver",
        "nodes/BranchSelector",
        "nodes/CursorCloudFactory",
        "nodes/CursorRemoteFactory",
        "nodes/ClaudeCloudFactory",
        "nodes/ClaudeCodeFactory",
        "nodes/CursorSkill",
        "nodes/Pulse",
        "nodes/VisionBoard",
        "nodes/GhAccessNode",
        "nodes/Folder",
        "nodes/FreehandCommand",
        "nodes/IssueBuilder",
        "nodes/Model",
        "nodes/TaskStage",
        "nodes/WorkOrderStage",
        "nodes/Switch",
        "nodes/StickyNote",
        "nodes/Webhook",
        "nodes/PRNumber",
    )
]

# Nothing in compose publishes this port, so flushing it cannot reach samdesk-redis.
FENCED_REDIS_URL = "redis://127.0.0.1:6390/0"
# Captured before the autouse fence. Empty means "unset", not the operator default.
_EXPLICIT_REDIS_URL = (os.environ.get("REDIS_URL") or "").strip()
# The compose bus port. Any URL on it is refused whatever the host: the bus is
# reachable as 127.0.0.1, localhost, ``redis``, ``canvas``, host.docker.internal,
# 127.0.0.2, 127.1, 0.0.0.0, [::ffff:127.0.0.1] and more.
_LIVE_COMPOSE_REDIS_PORT = 6379
# Schemes ``redis.Redis.from_url`` accepts that name a TCP port. Everything else
# (``unix://`` sockets, unknown schemes) cannot be proven off the bus: refused.
_TCP_REDIS_SCHEMES = frozenset({"redis", "rediss"})
# Env vars source code reads to find Redis (``resolve_redis_url`` and
# ``resolve_factory_redis_url``). Both are fenced.
REDIS_ENV_VARS = ("REDIS_URL", "SAMDESK_FACTORY_REDIS_URL")
# A port nothing listens on, for tests that need Redis to be down.
CLOSED_REDIS_URL = "redis://127.0.0.1:1/0"

ARTIFACTS_ROOT = ROOT / "tests" / "_artifacts"


def pytest_collection_modifyitems(config, items) -> None:
    """Mark ``redis_client`` users ``redis``; fork each canvas test on POSIX.

    Recreating a Dear PyGui viewport context in one process corrupts the heap
    on Linux, and a later boot segfaults
    (Docs/Bugs/canvas_context_recreate_segfault.md).
    """
    can_fork = hasattr(os, "fork")
    for item in items:
        # ``fixturenames`` is the closure, so indirect users (CursorCloudFactory,
        # workorders, read_stream, trace_db) count too.
        if "redis_client" in getattr(item, "fixturenames", ()):
            item.add_marker(pytest.mark.redis)
        if can_fork and item.get_closest_marker("canvas") is not None:
            item.add_marker(pytest.mark.forked)


def _is_live_compose_redis(url: str) -> bool:
    """True when ``url`` may be the compose bus, so pytest must not FLUSHDB it.

    Refused: any ``unix://`` socket URL, and any URL whose port is 6379 (explicit,
    or implied by ``redis://`` / ``rediss://`` when the port is omitted), whatever
    the host. A URL that cannot be parsed is refused too. Any database index
    counts; trace keys live on db 1 of the same server.
    """
    text = (url or "").strip()
    if not text:
        return False
    try:
        parsed = urlparse(text)
        scheme = (parsed.scheme or "").lower()
        if scheme not in _TCP_REDIS_SCHEMES:
            return True  # unix://, redis+unix://, unknown, or no scheme at all
        port = parsed.port or _LIVE_COMPOSE_REDIS_PORT
    except ValueError:
        return True
    return port == _LIVE_COMPOSE_REDIS_PORT


def redis_url_for_tests(explicit: str | None = None) -> str:
    """Redis ``redis_client`` may flush.

    An explicit ``REDIS_URL`` that is not the compose bus (see
    ``_is_live_compose_redis``) is used as-is so a throwaway server still works
    (``redis://127.0.0.1:6391/0``). Unset, empty, and anything on port 6379 or a
    unix socket stay on the fenced port.
    """
    raw = _EXPLICIT_REDIS_URL if explicit is None else explicit
    text = (raw or "").strip()
    if text and not _is_live_compose_redis(text):
        return text
    return FENCED_REDIS_URL


@pytest.fixture(autouse=True)
def _fence_redis_url(monkeypatch: pytest.MonkeyPatch):
    """Point REDIS_URL at an unreachable port unless a fixture opts back in.

    ``SAMDESK_FACTORY_REDIS_URL`` wins over ``REDIS_URL`` in
    ``resolve_factory_redis_url``, so an inherited value would bypass the fence.
    It is removed; a test that needs it sets it itself.
    """
    monkeypatch.setenv("REDIS_URL", FENCED_REDIS_URL)
    monkeypatch.delenv("SAMDESK_FACTORY_REDIS_URL", raising=False)


@pytest.fixture
def redis_down(monkeypatch: pytest.MonkeyPatch) -> str:
    """Force every Redis URL source code reads to a closed port.

    For tests that assert behavior while Redis is unreachable (file fallback).
    The fenced port 6390 is not enough: someone may have a server there. The
    trace writers' shared client is also replaced by one that fails at once:
    a real connect to a closed port costs ~2s per test on Windows.
    """
    import redis as redis_lib
    from samdesk_contracts import trace

    class _Unreachable:
        def __getattr__(self, name: str):
            def _call(*_args, **_kwargs):
                raise redis_lib.ConnectionError(f"Redis is down (test): {name}")

            return _call

    for name in REDIS_ENV_VARS:
        monkeypatch.setenv(name, CLOSED_REDIS_URL)
    monkeypatch.setattr(trace, "trace_redis", lambda *_a, **_k: _Unreachable())
    return CLOSED_REDIS_URL


@pytest.fixture(autouse=True)
def _isolate_samdesk_logs(tmp_path, monkeypatch):
    """Keep session transcripts out of the worktree ``output/``."""
    monkeypatch.setenv("SAMDESK_LOGS_ROOT", str(tmp_path / "output"))
    monkeypatch.delenv("SAMDESK_LOGS_DIR", raising=False)


@pytest.fixture(autouse=True)
def _isolate_running_set(tmp_path, monkeypatch):
    """A Supervisor started by a test boots an empty running set, never the
    developer's ``graphs/RUNNING`` (which would spawn graph runners)."""
    monkeypatch.setenv("SAMDESK_RUNNING_FILE", str(tmp_path / "RUNNING"))


WORK_CONTRACT_FIELDS = frozenset(
    {
        "order_id",
        "repo_url",
        "issue",
        "title",
        "instructions",
        "graphtype",
        "input_id",
    }
)
CLOUDFINISHED_CANONICAL_FIELDS = frozenset(
    {"agent_id", "order_id", "status", "pr_url"}
)
CLOUDRUN_CANONICAL_FIELDS = frozenset(
    {
        "order_id",
        "repo_url",
        "title",
        "status",
        "pr_url",
        "run_id",
        "issue",
        "repo",
        "ref",
    }
)

TEST_INPUT_ID = "test-factory"

# Background poll intervals, shortened so a test does not wait on production
# cadence. Patched per test; module defaults are untouched.
FAST_POLL_SEC = 0.1


@pytest.fixture(scope="session")
def issue_selector_module() -> ModuleType:
    import issue_selector_app

    return issue_selector_app


@pytest.fixture(scope="session")
def merge_resolver_module() -> ModuleType:
    import merge_resolver_app

    return merge_resolver_app


@pytest.fixture(scope="session")
def cloud_factory_module() -> ModuleType:
    from cloud_factory_frontend import app

    return app


@pytest.fixture
def redis_client(monkeypatch: pytest.MonkeyPatch):
    """Flush a test Redis. Never the live compose bus. Skip if unreachable."""
    import redis as redis_lib

    url = redis_url_for_tests()
    if _is_live_compose_redis(url):
        pytest.skip(f"refusing to flush the live compose Redis at {url}")

    monkeypatch.setenv("REDIS_URL", url)
    client = redis_lib.Redis.from_url(
        url, decode_responses=True, socket_connect_timeout=2
    )
    try:
        client.ping()
    except Exception as exc:  # noqa: BLE001
        reason = f"Redis not reachable at {url}: {exc}"
        if _EXPLICIT_REDIS_URL and _is_live_compose_redis(_EXPLICIT_REDIS_URL):
            reason += (
                f"; refused to flush the live compose Redis at {_EXPLICIT_REDIS_URL}"
            )
        pytest.skip(reason)

    client.flushdb()
    try:
        yield client
    finally:
        client.flushdb()
        client.close()


@pytest.fixture
def artifacts_dir(request: pytest.FixtureRequest) -> Path:
    """Per-test directory for screenshots, kept in the repo so agents can find them."""
    safe = request.node.name.replace("[", "_").replace("]", "").replace("/", "_")
    path = ARTIFACTS_ROOT / safe
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def offline_preview():
    """Build standalone node views with the developer preview's model binding."""
    from preview_binding import bind_preview_models

    with bind_preview_models():
        yield


@pytest.fixture
def fast_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shorten FE background poll intervals so tests do not wait on real cadence."""
    import gh_access_model
    from cloud_factory_frontend import app as cloud_factory_app

    for module in (
        cloud_factory_app,
        gh_access_model,
    ):
        monkeypatch.setattr(module, "POLL_INTERVAL_SEC", FAST_POLL_SEC)


@contextlib.contextmanager
def inprocess_canvas(tmp_path: Path, artifacts_dir: Path, monkeypatch: pytest.MonkeyPatch, **options: Any):
    """A viewer canvas attached to a graph runner on a thread of this process.

    The runner is the real ``GraphRunner`` (``harness.runner``), so a test can
    patch node doubles with monkeypatch and read a member's model with
    ``harness.live_model``; the canvas still talks to it only over Redis.
    """
    import json
    import threading
    import uuid

    from samdesk_ui import frame_pump
    from samdesk_canvas.testing import CanvasHarness
    from samdesk_runtime.runner import GraphRunner

    graphs_root = tmp_path / "graphs"
    graphs_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SAMDESK_GRAPHS_ROOT", str(graphs_root))
    frame_pump.reset()
    graph_path = graphs_root / "graph.json"
    graph_path.write_text(json.dumps({"members": {}, "connections": []}), encoding="utf-8")
    runner = GraphRunner(
        "graph",
        runner_id=uuid.uuid4().hex,
        redis_url=os.environ["REDIS_URL"],
        graphs_root=graphs_root,
        supervisor_grace=None,
        hard_exit=False,
        heartbeat_interval=0.5,
    )
    runner.open()
    runner_thread = threading.Thread(target=runner.serve, daemon=True)
    runner_thread.start()
    assert wait_for(
        lambda: runner.redis.exists("RUNNER:STATE:graph"), timeout=10
    ), "in-process graph runner did not publish its initial state"

    options.setdefault("supervisor_panel", False)
    canvas = CanvasHarness(graph_path=graph_path, artifacts_dir=artifacts_dir, **options)
    canvas.runner = runner
    canvas.boot()
    try:
        yield canvas
    finally:
        canvas.shutdown()
        runner.scheduler.stop()
        runner_thread.join(timeout=5)
        runner.close()
        frame_pump.reset()


@pytest.fixture
def harness(
    tmp_path: Path,
    artifacts_dir: Path,
    fast_polling: None,
    monkeypatch: pytest.MonkeyPatch,
):
    """A viewer canvas attached to an in-process runner on an isolated graph."""
    with inprocess_canvas(tmp_path, artifacts_dir, monkeypatch) as canvas:
        yield canvas


@pytest.fixture
def mcp_harness(runner_canvas, monkeypatch):
    """Serve MCP from the operator viewer attached to a fenced graph runner."""
    for name in ("SAMDESK_MCP", "SAMDESK_MCP_READONLY", "SAMDESK_MCP_BIND"):
        monkeypatch.delenv(name, raising=False)
    return runner_canvas("graph", mcp=True)


@pytest.fixture
def mcp(mcp_harness):
    """The real SDK client, connected to ``mcp_harness`` over Streamable HTTP."""
    from mcp_harness import McpClient

    client = McpClient(mcp_harness)
    try:
        yield client
    finally:
        client.close()


@pytest.fixture
def fake_gh(monkeypatch: pytest.MonkeyPatch):
    """Swap GitHub REST (``github_request``) for canned answers — no network, no auth."""
    import samdesk_contracts.human_gate as human_gate
    from samdesk_canvas.testing import FakeGh

    gh = FakeGh()
    monkeypatch.setattr(human_gate, "github_request", gh)
    return gh


@pytest.fixture
def fake_cloud_factory():
    """``bc-`` ids and a canned PR URL instead of a Cursor-hosted VM."""
    from samdesk_canvas.testing import FakeCloudFactory

    return FakeCloudFactory()


@pytest.fixture
def CursorCloudFactory(redis_client, fake_cloud_factory):
    """The real BE loop with a fake runtime: the registry and WORK listen are real."""
    from CloudFactoryManager.manager import CloudFactoryManager

    manager = CloudFactoryManager(
        redis=redis_client,
        runtime=fake_cloud_factory,
        input_id=TEST_INPUT_ID,
        run_poll_interval=0.0,
        retry_delay=0.0,
    )
    manager.ensure_listen()
    return manager


def _published_orders(redis_client, channel: str):
    """Subscribe before the test body, then collect published field maps."""
    import time

    from samdesk_contracts.wire.signal import FieldInbox

    inbox = FieldInbox(redis_client, channel)
    inbox.listen()
    collected: list[dict[str, str]] = []

    def _read() -> list[tuple[str, dict[str, str]]]:
        deadline = time.monotonic() + 0.5
        collected.extend(inbox.drain(timeout=0.0))
        while not collected and time.monotonic() < deadline:
            collected.extend(inbox.drain(timeout=0.05))
        return [(str(i), fields) for i, fields in enumerate(collected)]

    return inbox, _read


@pytest.fixture
def workorders(redis_client):
    """WORK hashes posted by a dispatch, as (order_id, fields)."""
    from samdesk_contracts.wire import work as work_wire

    def _read() -> list[tuple[str, dict[str, str]]]:
        rows = work_wire.list_work(redis_client)
        return [(str(fields.get("order_id") or ""), fields) for fields in rows]

    return _read


def wire_pins(harness, output, output_pin: str, input, input_pin: str):
    """Cable ``output_pin.out`` into ``input_pin.in``."""
    from samdesk_ui.cables import pin_tag

    src = pin_tag(output.tag_prefix, output_pin, "out")
    dst = pin_tag(input.tag_prefix, input_pin, "in")
    harness.board.on_link("graph_editor", (src, dst))
    harness.settle()  # the cable is a design command: wait for the runner's answer
    return input


def attach_model(harness, input, model: str):
    """Drop a Model node, put ``model`` on the short list, and cable it into ``input``."""
    node = harness.drop("Model")
    assert harness.act(node, "SELECT_MODEL", model=model)
    assert harness.act(node, "USE_MODEL", model=model)
    return wire_pins(harness, node, "model", input, "model")


def wait_listening(harness, driver, timeout: float = 5.0) -> None:
    """Wait until the runner has subscribed ``driver``'s WORK channel (an address sink)."""
    harness.settle()
    sub = harness.runner.host.member(driver.member_id).work_subscription
    assert sub is not None, f"{driver.node_name} is not an address sink"
    assert sub.wait_ready(timeout), f"{driver.node_name} never subscribed WORK:{driver.member_id}"


def wait_delivered(harness, workorders, factory):
    """Wait until Task Stage has handed the one order to ``factory``."""

    def _ready() -> bool:
        rows = workorders()
        if len(rows) != 1:
            return False
        fields = rows[0][1]
        return fields.get("input_id") == factory.member_id and fields.get("when") == "now"

    harness.wait_until(_ready, message="the work stage to deliver the package")
    return workorders()[0]


def attach_factory(harness, output, manager=None):
    """Drop Task Stage and CursorCloudFactory, and cable work_order → task.

    The stage subscribes before this returns, so a later dispatch is not lost.
    """
    stage = harness.drop("TaskStage")
    wire_pins(harness, output, "work_order", stage, "work_order")
    factory = harness.drop("CursorCloudFactory")
    wire_pins(harness, stage, "task", factory, "task")
    wait_listening(harness, stage)
    if manager is not None:
        manager.set_input_id(factory.member_id)
        manager.ensure_listen()
    return factory


def signal_poll(driver, harness=None) -> None:
    """Fire a board's poll the way a WHEN cable would (a POLL_REMOTE request)."""
    if harness is not None:
        harness.act(driver, "POLL_REMOTE")
        return
    name = getattr(driver, "node_name", "")
    if name == "MergeResolver":
        from merge_resolver_app import poll_remote
    else:
        from issue_selector_app import poll_remote

    poll_remote(driver.tag_prefix)


def attach_git(harness, input, url: str):
    """Drop a GH Access Node, set its URL, and cable REPO out into ``input``."""
    from samdesk_ui.cables import pin_tag

    git = harness.drop("GhAccessNode")
    git.type_into("git_url", url)
    src = pin_tag(git.tag_prefix, "repo", "out")
    dst = pin_tag(input.tag_prefix, "repo", "in")
    harness.board.on_link("graph_editor", (src, dst))
    return git


@pytest.fixture
def read_stream(redis_client):
    """Read any stream as (entry_id, fields) in stream order."""

    def _read(stream: str) -> list[tuple[str, dict[str, str]]]:
        return list(redis_client.xrange(stream))

    return _read


# --- the canvas as a viewer (#504) -------------------------------------------------
#
# ``runner_stack`` is a real Supervisor (in this process, as the Engine runs it)
# that spawns the real runner module (``python -m samdesk_runtime.runner``) for
# each graph started with ``stack.start(name, document)``, on the test Redis.
# Factory back-ends are swapped for a sleeping process (no Cursor calls).
# ``runner_canvas`` boots the operator board (a viewer) on one of those graphs.
# Both are function-scoped: canvas tests are forked one per process on Linux.

SLEEPER_ARGV = [sys.executable, "-c", "import time; time.sleep(300)"]


def wait_for(predicate, timeout: float = 20.0, step: float = 0.05) -> bool:
    """Poll ``predicate`` (no frames pumped) until it holds or ``timeout`` passes."""
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


def ask_runner(client, request):
    """Send any runner-protocol request and wait for its reply (tests only)."""
    from samdesk_contracts.runner.requester import send_request

    return send_request(client, request)


class RunnerStack:
    """The Supervisor plus the graphs it runs. See the section comment above."""

    def __init__(self, client, graphs: Path, supervisor) -> None:
        self.client = client
        self.graphs = graphs
        self.supervisor = supervisor

    def write(self, name: str, document: dict | None = None) -> Path:
        import json

        path = self.graphs / f"{name}.json"
        path.write_text(
            json.dumps(document or {"members": {}, "connections": []}, indent=2), encoding="utf-8"
        )
        return path

    def start(self, name: str, document: dict | None = None, *, write: bool = True) -> Path:
        """Write ``graphs/<name>.json`` and ``lifecycle start`` it; return once it runs."""
        from samdesk_contracts.runner import protocol as rp

        path = self.write(name, document) if write else self.graphs / f"{name}.json"
        reply = ask_runner(self.client, rp.lifecycle_start(name, sender="test"))
        assert reply.ok, reply
        assert self.wait_running(name), f"runner for {name} did not come up"
        return path

    def wait_running(self, name: str, timeout: float = 30.0) -> bool:
        from samdesk_contracts.runner import protocol as rp

        def up() -> bool:
            beat = self.client.hgetall(rp.heartbeat_key(name))
            return beat.get("status") == rp.GRAPH_RUNNING and bool(
                self.client.exists(rp.state_key(name))
            )

        return wait_for(up, timeout)

    def stop(self, name: str) -> None:
        from samdesk_contracts.runner import protocol as rp

        reply = ask_runner(self.client, rp.lifecycle_stop(name, sender="test"))
        assert reply.ok, reply

    def state(self, name: str):
        from samdesk_contracts.runner import protocol as rp

        fields = self.client.hgetall(rp.state_key(name))
        return rp.parse_graph_snapshot(fields) if fields else None

    def member(self, name: str, member_id: str):
        from samdesk_contracts.runner import protocol as rp

        fields = self.client.hgetall(rp.member_key(name, member_id))
        return rp.parse_member_snapshot(fields) if fields else None


@pytest.fixture
def runner_stack(redis_client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request):
    from samdesk_contracts import BeSpec
    from samdesk_engine.supervisor import Supervisor
    from samdesk_engine.supervisor.runners import RestartPolicy

    graphs = tmp_path / "graphs"
    graphs.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SAMDESK_GRAPHS_ROOT", str(graphs))
    sleepers = {
        name: BeSpec(name=name, argv=list(SLEEPER_ARGV))
        for name in ("CursorCloudFactory", "CursorRemoteFactory")
    }
    # A test may exercise a real back-end with injected provider doubles.
    for name, script in getattr(request, "param", {}).items():
        sleepers[name] = BeSpec(name=name, argv=[sys.executable, str(script)])
    monkeypatch.setattr(
        "samdesk_engine.supervisor.executor.discover_backends", lambda: dict(sleepers)
    )
    supervisor = Supervisor(
        graphs_dir=graphs,
        running_file=graphs / "RUNNING",
        runner_stop_grace=3.0,
        runner_heartbeat_grace=15.0,
        runner_monitor_interval=0.1,
        restart_policy=RestartPolicy(
            backoff_base=0.1, backoff_max=0.5, max_restarts=3, stable_seconds=60
        ),
    )
    assert supervisor.start()
    assert supervisor.wait_ready(20)
    try:
        yield RunnerStack(redis_client, graphs, supervisor)
    finally:
        supervisor.stop()


@pytest.fixture
def runner_canvas(runner_stack, artifacts_dir: Path):
    """``make(name, document=None, start=True)`` boots the viewer board on ``graphs/<name>.json``."""
    from samdesk_ui import frame_pump
    from samdesk_canvas.testing import CanvasHarness

    made: list = []

    def make(name: str = "view", document: dict | None = None, *, start: bool = True, **options):
        if start:
            path = runner_stack.start(name, document)
        else:
            path = runner_stack.write(name, document)
        frame_pump.reset()
        options.setdefault("supervisor_panel", False)
        canvas = CanvasHarness(graph_path=path, artifacts_dir=artifacts_dir, **options)
        made.append(canvas)
        canvas.boot()
        if start:
            canvas.wait_attached()
        return canvas

    try:
        yield make
    finally:
        for canvas in made:
            canvas.shutdown()
        frame_pump.reset()

@pytest.fixture
def node_graph(redis_client, monkeypatch):
    """Node composition without a viewport; only GitHub and the vendor are faked."""
    import redis
    import model_model
    from node_graph import NodeGraph

    monkeypatch.setattr(model_model, "load_catalog", lambda: [])
    monkeypatch.setattr(model_model, "list_anthropic_models", model_model.static_anthropic_catalog)
    graph = NodeGraph(lambda: redis.Redis.from_url(os.environ["REDIS_URL"], decode_responses=True))
    try:
        yield graph
    finally:
        graph.close()
