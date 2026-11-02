"""Fixtures for the agent-piloted integration suite.

See [`Docs/integration_testing.md`](../Docs/integration_testing.md) for what these
tests are for and where the chain is cut.

Discovery imports nodes from this worktree. These source directories stay at
the front of ``sys.path`` so collection still resolves this checkout when an
older editable install is on the interpreter's path.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import ModuleType
from urllib.parse import urlparse

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "source"

sys.path[:0] = [
    str(SOURCE / part)
    for part in (
        "SamDesk-Contracts",
        "SamDesk-Canvas",
        "SamDesk-Engine",
        "nodes/WorkDispatcher",
        "nodes/MergeManager",
        "nodes/PRManager",
        "nodes/CloudFactory",
        "nodes/CloudRemote",
        "nodes/Pulse",
        "nodes/VisionBoard",
        "nodes/Git",
        "nodes/Folder",
        "nodes/GitIssueBuilder",
        "nodes/Model",
        "nodes/WorkStage",
        "nodes/Switch",
        "nodes/GitWebhook",
        "nodes/PullNumber",
    )
]

# Nothing in compose publishes this port, so flushing it cannot reach samdesk-redis.
FENCED_REDIS_URL = "redis://127.0.0.1:6390/0"
# Captured before the autouse fence. Empty means "unset", not the operator default.
_EXPLICIT_REDIS_URL = (os.environ.get("REDIS_URL") or "").strip()
# Hosts that name the compose bus. ``redis`` is the service DNS inside the
# canvas container; the others are how a host process reaches the published port.
_LIVE_COMPOSE_REDIS_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "redis"})
_LIVE_COMPOSE_REDIS_PORT = 6379

ARTIFACTS_ROOT = ROOT / "tests" / "_artifacts"


def pytest_collection_modifyitems(config, items) -> None:
    """Run each canvas test in a forked child on POSIX.

    Recreating a Dear PyGui viewport context in one process corrupts the heap
    on Linux, and a later boot segfaults
    (Docs/Bugs/canvas_context_recreate_segfault.md).
    """
    if not hasattr(os, "fork"):
        return
    for item in items:
        if item.get_closest_marker("canvas") is not None:
            item.add_marker(pytest.mark.forked)


def _is_live_compose_redis(url: str) -> bool:
    """True when ``url`` addresses the compose bus pytest must not FLUSHDB.

    Any database index counts. Trace keys live on db 1 of that same server,
    so a different path on the compose host is still the live instance.
    """
    text = (url or "").strip()
    if not text:
        return False
    parsed = urlparse(text)
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    port = parsed.port or _LIVE_COMPOSE_REDIS_PORT
    return host in _LIVE_COMPOSE_REDIS_HOSTS and port == _LIVE_COMPOSE_REDIS_PORT


def redis_url_for_tests(explicit: str | None = None) -> str:
    """Redis ``redis_client`` may flush.

    An explicit ``REDIS_URL`` that is not the compose bus is used as-is so a
    throwaway server still works. Unset, empty, and the live compose URL
    (``127.0.0.1:6379`` or ``redis:6379``) stay on the fenced port.
    """
    raw = _EXPLICIT_REDIS_URL if explicit is None else explicit
    text = (raw or "").strip()
    if text and not _is_live_compose_redis(text):
        return text
    return FENCED_REDIS_URL


@pytest.fixture(autouse=True)
def _fence_redis_url(monkeypatch: pytest.MonkeyPatch):
    """Point REDIS_URL at an unreachable port unless a fixture opts back in."""
    monkeypatch.setenv("REDIS_URL", FENCED_REDIS_URL)


@pytest.fixture(autouse=True)
def _isolate_samdesk_logs(tmp_path, monkeypatch):
    """Keep Supervisor session transcripts out of the worktree ``metrics/``."""
    monkeypatch.setenv("SAMDESK_LOGS_ROOT", str(tmp_path / "metrics"))
    monkeypatch.delenv("SAMDESK_LOGS_DIR", raising=False)


WORK_CONTRACT_FIELDS = frozenset(
    {
        "order_id",
        "repo_url",
        "issue",
        "title",
        "instructions",
        "graphtype",
        "sink_id",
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

TEST_SINK_ID = "test-factory"

# Background poll intervals, shortened so a test does not wait on production
# cadence. Patched per test; module defaults are untouched.
FAST_POLL_SEC = 0.1


@pytest.fixture(scope="session")
def work_dispatcher_module() -> ModuleType:
    import work_dispatcher_app

    return work_dispatcher_app


@pytest.fixture(scope="session")
def merge_manager_module() -> ModuleType:
    import merge_manager_app

    return merge_manager_app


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
def fast_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shorten FE background poll intervals so tests do not wait on real cadence."""
    import git_app
    from cloud_factory_frontend import app as cloud_factory_app

    for module in (
        cloud_factory_app,
        git_app,
    ):
        monkeypatch.setattr(module, "POLL_INTERVAL_SEC", FAST_POLL_SEC)


@pytest.fixture
def harness(
    tmp_path: Path,
    artifacts_dir: Path,
    fast_polling: None,
    monkeypatch: pytest.MonkeyPatch,
):
    """A booted canvas on an isolated graph, torn down completely afterwards."""
    from samdesk_contracts import frame_pump
    from samdesk_contracts.testing import CanvasHarness

    graphs_root = tmp_path / "Graphs"
    graphs_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SAMDESK_GRAPHS_ROOT", str(graphs_root))
    frame_pump.reset()
    canvas = CanvasHarness(
        graph_path=tmp_path / "graph.json",
        artifacts_dir=artifacts_dir,
        supervisor_panel=False,
    )
    canvas.boot()
    try:
        yield canvas
    finally:
        canvas.shutdown()
        frame_pump.reset()


@pytest.fixture
def fake_gh(monkeypatch: pytest.MonkeyPatch):
    """Swap GitHub REST (``github_request``) for canned answers — no network, no auth."""
    import samdesk_contracts.human_gate as human_gate
    from samdesk_contracts.testing import FakeGh

    gh = FakeGh()
    monkeypatch.setattr(human_gate, "github_request", gh)
    return gh


@pytest.fixture
def fake_cloud_factory():
    """``bc-`` ids and a canned PR URL instead of a Cursor-hosted VM."""
    from samdesk_contracts.testing import FakeCloudFactory

    return FakeCloudFactory()


@pytest.fixture
def cloud_factory(redis_client, fake_cloud_factory):
    """The real BE loop with a fake runtime: the registry and WORK listen are real."""
    from CloudFactoryManager.manager import CloudFactoryManager

    manager = CloudFactoryManager(
        redis=redis_client,
        runtime=fake_cloud_factory,
        sink_id=TEST_SINK_ID,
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


def wire_pins(harness, source, source_pin: str, sink, sink_pin: str):
    """Cable ``source_pin.out`` into ``sink_pin.in``."""
    from samdesk_contracts.cables import pin_tag

    src = pin_tag(source.tag_prefix, source_pin, "out")
    dst = pin_tag(sink.tag_prefix, sink_pin, "in")
    harness.board.on_link("graph_editor", (src, dst))
    return sink


def attach_model(harness, sink, model: str):
    """Drop a Model node, put ``model`` on the short list, and cable it into ``sink``."""
    from model_app import select_model, use_model

    node = harness.drop("model")
    assert select_model(node.tag_prefix, model)
    assert use_model(node.tag_prefix, model)
    return wire_pins(harness, node, "model", sink, "model")


def wait_delivered(harness, workorders, factory):
    """Wait until the work stage has handed the one order to ``factory``."""

    def _ready() -> bool:
        rows = workorders()
        if len(rows) != 1:
            return False
        fields = rows[0][1]
        return fields.get("sink_id") == factory.member_id and fields.get("when") == "now"

    harness.wait_until(_ready, message="the work stage to deliver the package")
    return workorders()[0]


def attach_factory(harness, source, manager=None):
    """Drop a work stage and CloudFactory, and cable whatwhy → where.

    The stage subscribes before this returns, so a later dispatch is not lost.
    """
    from work_stage_app import ensure_listen

    stage = harness.drop("work_stage")
    wire_pins(harness, source, "whatwhy", stage, "whatwhy")
    factory = harness.drop("cloud_factory")
    wire_pins(harness, stage, "where", factory, "where")
    assert ensure_listen(stage.tag_prefix)
    if manager is not None:
        manager.set_sink_id(factory.member_id)
        manager.ensure_listen()
    return factory


def signal_poll(driver) -> None:
    """Fire a node's poll the way a POLL or WILDCARD cable would."""
    name = getattr(driver, "node_name", "")
    if name == "merge_manager":
        from merge_manager_app import poll_remote
    else:
        from work_dispatcher_app import poll_remote

    poll_remote(driver.tag_prefix)


def attach_git(harness, sink, url: str):
    """Drop a Git node, set its URL, and cable GIT out into ``sink``."""
    from samdesk_contracts.cables import pin_tag

    git = harness.drop("git")
    git.type_into("git_url", url)
    src = pin_tag(git.tag_prefix, "git", "out")
    dst = pin_tag(sink.tag_prefix, "git", "in")
    harness.board.on_link("graph_editor", (src, dst))
    return git


@pytest.fixture
def read_stream(redis_client):
    """Read any stream as (entry_id, fields) in stream order."""

    def _read(stream: str) -> list[tuple[str, dict[str, str]]]:
        return list(redis_client.xrange(stream))

    return _read
