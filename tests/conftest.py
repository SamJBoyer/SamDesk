"""Fixtures for the agent-piloted integration suite.

See [`Docs/integration_testing.md`](../Docs/integration_testing.md) for what these
tests are for and where the chain is cut.

Nodes are installed editable into the MEGADESK conda env, which may point at a
different checkout. Putting this repo's source directories at the front of
``sys.path`` makes the suite test *this* worktree.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent

sys.path[:0] = [
    str(ROOT / part)
    for part in (
        "MegaDesk-Contracts",
        "MegaDesk-Canvas",
        "Nodes/HumanGates/WorkDispatcher",
        "Nodes/HumanGates/AutoIntegrate",
        "Nodes/PRManager",
        "Nodes/Factory/CloudFactory",
    )
]

from megadesk_contracts.supervisor_client import (
    DEFAULT_REDIS_URL,
    HOST_PYTEST_EPHEMERAL_DB,
    REDIS_DB_EPHEMERAL,
    REDIS_DB_PERSISTENT,
    redis_url_db,
    redis_url_with_db,
    resolve_redis_pair,
)

# Redis pair dedicated to tests. Live 0/1 is never flushed. If REDIS_URL already
# names a non-live pair, honor it. Host pytest uses 14/15.
def _isolate_pytest_redis_url() -> str:
    raw = (os.environ.get("REDIS_URL") or DEFAULT_REDIS_URL).strip() or DEFAULT_REDIS_URL
    db = redis_url_db(raw)
    if db in (REDIS_DB_EPHEMERAL, REDIS_DB_PERSISTENT):
        return redis_url_with_db(raw, HOST_PYTEST_EPHEMERAL_DB)
    ephemeral, _persistent = resolve_redis_pair(raw)
    return redis_url_with_db(raw, ephemeral)


os.environ["REDIS_URL"] = _isolate_pytest_redis_url()
TEST_REDIS_URL = os.environ["REDIS_URL"]
TEST_EPHEMERAL_DB, TEST_PERSISTENT_DB = resolve_redis_pair(TEST_REDIS_URL)
PROTECTED_REDIS_DBS = frozenset({REDIS_DB_EPHEMERAL, REDIS_DB_PERSISTENT})

ARTIFACTS_ROOT = ROOT / "tests" / "_artifacts"


@pytest.fixture(autouse=True)
def _isolate_megadesk_logs(tmp_path, monkeypatch):
    """Keep Supervisor session transcripts out of the worktree ``Logs/``."""
    monkeypatch.setenv("MEGADESK_LOGS_ROOT", str(tmp_path / "Logs"))
    monkeypatch.delenv("MEGADESK_LOGS_DIR", raising=False)


CLOUDORDER_CANONICAL_FIELDS = frozenset(
    {
        "order_id",
        "repo_url",
        "ref",
        "title",
        "instructions",
        "model",
        "auto_pr",
        "pictures",
        "issue",
    }
)
CLOUDFINISHED_CANONICAL_FIELDS = frozenset(
    {"agent_id", "order_id", "status", "pr_url"}
)
CLOUDRUN_CANONICAL_FIELDS = frozenset(
    {"order_id", "repo_url", "title", "status", "pr_url", "run_id"}
)

CLOUDORDER_GROUP = "cloud_factory"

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
def redis_client():
    """A flushed client on the test DB. Skips when no Redis is reachable."""
    import redis as redis_lib

    client = redis_lib.Redis.from_url(
        TEST_REDIS_URL, decode_responses=True, socket_connect_timeout=2
    )
    try:
        client.ping()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Redis not reachable at {TEST_REDIS_URL}: {exc}")

    db = client.connection_pool.connection_kwargs.get("db")
    assert db == TEST_EPHEMERAL_DB and db not in PROTECTED_REDIS_DBS, (
        f"Refusing to flush Redis DB {db}; tests only own pair "
        f"{TEST_EPHEMERAL_DB}/{TEST_PERSISTENT_DB}"
    )
    client.flushdb()
    try:
        yield client
    finally:
        client.flushdb()
        client.close()


@pytest.fixture
def persistent_client():
    """A flushed client on the test persistent DB (15 when host pytest owns 14/15)."""
    import redis as redis_lib

    client = redis_lib.Redis.from_url(
        redis_url_with_db(TEST_REDIS_URL, TEST_PERSISTENT_DB),
        decode_responses=True,
        socket_connect_timeout=2,
    )
    try:
        client.ping()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Redis not reachable at {TEST_REDIS_URL}: {exc}")

    db = client.connection_pool.connection_kwargs.get("db")
    assert db == TEST_PERSISTENT_DB and db not in PROTECTED_REDIS_DBS, (
        f"Refusing to flush Redis DB {db}; tests only own pair "
        f"{TEST_EPHEMERAL_DB}/{TEST_PERSISTENT_DB}"
    )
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
    import auto_integrate_app
    import pr_manager_app
    import work_dispatcher_app
    from cloud_factory_frontend import app as cloud_factory_app

    for module in (
        work_dispatcher_app,
        auto_integrate_app,
        pr_manager_app,
        cloud_factory_app,
    ):
        monkeypatch.setattr(module, "POLL_INTERVAL_SEC", FAST_POLL_SEC)


@pytest.fixture
def harness(tmp_path: Path, artifacts_dir: Path, fast_polling: None):
    """A booted canvas on an isolated graph, torn down completely afterwards."""
    from megadesk_contracts import frame_pump
    from megadesk_contracts.testing import CanvasHarness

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
def git_floor(tmp_path: Path):
    """A real git Floor with a pushable local origin."""
    from megadesk_contracts.testing import GitFloor

    floor = GitFloor(tmp_path / "floor-root", repo="widgets")
    floor.create()
    try:
        yield floor
    finally:
        floor.destroy()


@pytest.fixture
def fake_gh(
    monkeypatch: pytest.MonkeyPatch,
    work_dispatcher_module: ModuleType,
    auto_integrate_module: ModuleType,
    pr_manager_module: ModuleType,
):
    """Swap every GitHub poller's ``run_gh`` for canned answers — no network, no auth."""
    from megadesk_contracts.testing import FakeGh

    gh = FakeGh()
    for module in (work_dispatcher_module, auto_integrate_module, pr_manager_module):
        monkeypatch.setattr(module, "run_gh", gh)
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
    from megadesk_contracts.testing import FakeCloudFactory

    return FakeCloudFactory()


@pytest.fixture
def cloud_factory(redis_client, persistent_client, fake_cloud_factory):
    """The real BE loop with a fake runtime: the registry and acks are real."""
    from CloudFactoryManager.manager import CloudFactoryManager

    manager = CloudFactoryManager(
        ephemeral=redis_client,
        persistent=persistent_client,
        runtime=fake_cloud_factory,
        group=CLOUDORDER_GROUP,
        consumer="test-cloud-factory",
        run_poll_interval=0.0,
        retry_delay=0.0,
    )
    manager.ensure_group()
    return manager


def _published_orders(redis_client, channel: str):
    """Subscribe before the test body, then collect published field maps."""
    import time

    from megadesk_contracts.wire.signal import FieldInbox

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
def cloudorders(redis_client):
    """Collect published CLOUDORDER signals as (index, fields) in arrival order."""
    from megadesk_contracts.wire.cloud import CLOUDORDER_CHANNEL

    inbox, _read = _published_orders(redis_client, CLOUDORDER_CHANNEL)
    try:
        yield _read
    finally:
        inbox.close()


@pytest.fixture
def read_stream(redis_client):
    """Read any stream as (entry_id, fields) in stream order."""

    def _read(stream: str) -> list[tuple[str, dict[str, str]]]:
        return list(redis_client.xrange(stream))

    return _read
