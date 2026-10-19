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

import pytest

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "source"

sys.path[:0] = [
    str(SOURCE / part)
    for part in (
        "SamDesk-Contracts",
        "SamDesk-Canvas",
        "Nodes/WorkDispatcher",
        "Nodes/AutoIntegrate",
        "Nodes/PRManager",
        "Nodes/CloudFactory",
        "Nodes/CloudRemote",
        "Nodes/Pulse",
        "Nodes/Demo",
        "Nodes/Git",
        "Nodes/Folder",
        "Nodes/GitIssueBuilder",
        "Nodes/Agent",
    )
] + [str(SOURCE)]

from samdesk_contracts.supervisor_client import DEFAULT_REDIS_URL

# Unreachable by default so ordinary tests cannot flush or XADD live compose Redis.
FENCED_REDIS_URL = "redis://127.0.0.1:6390/0"
# Captured before the fence; redis_client opts back into this DB and may flush it.
_OPERATOR_REDIS_URL = (
    (os.environ.get("REDIS_URL") or DEFAULT_REDIS_URL).strip() or DEFAULT_REDIS_URL
)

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
        "model",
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
def auto_integrate_module() -> ModuleType:
    import auto_integrate_app

    return auto_integrate_app


@pytest.fixture(scope="session")
def cloud_factory_module() -> ModuleType:
    from cloud_factory_frontend import app

    return app


@pytest.fixture(scope="session")
def pr_manager_module() -> ModuleType:
    import pr_manager_app

    return pr_manager_app


@pytest.fixture
def redis_client(monkeypatch: pytest.MonkeyPatch):
    """Opt back into the operator REDIS_URL and flush that DB. Skip if unreachable."""
    import redis as redis_lib

    monkeypatch.setenv("REDIS_URL", _OPERATOR_REDIS_URL)
    client = redis_lib.Redis.from_url(
        _OPERATOR_REDIS_URL, decode_responses=True, socket_connect_timeout=2
    )
    try:
        client.ping()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Redis not reachable at {_OPERATOR_REDIS_URL}: {exc}")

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
def pr_scope_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect PRManager's PR checkouts out of the node package."""
    root = tmp_path / "PRScope"
    monkeypatch.setenv("PR_SCOPE_ROOT", str(root))
    return root


@pytest.fixture
def fake_cloud_factory():
    """``bc-`` ids and a canned PR URL instead of a Cursor-hosted VM."""
    from samdesk_contracts.testing import FakeCloudFactory

    return FakeCloudFactory()


@pytest.fixture
def cloud_factory(redis_client, fake_cloud_factory):
    """The real BE loop with a fake runtime: the registry and acks are real."""
    from CloudFactoryManager.manager import CloudFactoryManager

    manager = CloudFactoryManager(
        redis=redis_client,
        runtime=fake_cloud_factory,
        sink_id=TEST_SINK_ID,
        consumer="test-cloud-factory",
        run_poll_interval=0.0,
        retry_delay=0.0,
    )
    manager.ensure_group()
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


def wire_work(harness, source, sink, manager=None):
    """Cable WORK out → WORK in. Optionally retarget a test factory manager."""
    from samdesk_contracts.cables import pin_tag

    src = pin_tag(source.tag_prefix, "work", "out")
    dst = pin_tag(sink.tag_prefix, "work", "in")
    harness.board.on_link("graph_editor", (src, dst))
    if manager is not None:
        manager.set_sink_id(sink.member_id)
        manager.ensure_listen()
    return sink


def attach_factory(harness, source, manager=None):
    """Drop CloudFactory, cable WORK, and optionally rebind the test manager."""
    factory = harness.drop("cloud_factory")
    return wire_work(harness, source, factory, manager=manager)


def signal_poll(driver) -> None:
    """Fire a node's poll the way a POLL or WILDCARD cable would."""
    name = getattr(driver, "node_name", "")
    if name == "auto_integrate":
        from auto_integrate_app import poll_remote
    elif name == "pr_manager":
        from pr_manager_app import poll_remote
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
