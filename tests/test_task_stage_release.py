"""TaskStage WHEN releases one TASK.

Uncabled, an order is sent on arrival. Cabled, the stage holds the newest
unsent order until WHEN. A WHEN that arrives first stays armed for
``ARM_SEC`` and releases the next order inside that window. One WHEN, one TASK.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.signal import FieldInbox

REPO_URL = "https://github.com/acme/widgets"
STAGE = "task-stage-1"
FACTORY = "task-factory-1"


def _contract(**extra: Any) -> dict[str, Any]:
    contract: dict[str, Any] = {
        "repo_url": REPO_URL,
        "title": "Document the frame pump",
        "ref": "dev",
        "instructions": "Explain the reset.",
    }
    contract.update(extra)
    return contract


def _wait(check, *, timeout: float = 5.0, message: str = "the condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {message}")


def _deliver(redis_client, **extra: Any) -> str:
    deadline = time.monotonic() + 5.0
    while True:
        try:
            return work_wire.dispatch_work(redis_client, STAGE, _contract(**extra))
        except work_wire.WorkUndelivered:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def _held_title(node) -> str | None:
    with node._lock:
        held = node._held
        return None if not held else str(held.get("title") or "")


def _factory_orders(redis_client) -> list[dict[str, str]]:
    return [
        fields
        for fields in work_wire.list_work(redis_client, input_id=FACTORY)
        if fields.get("input_id") == FACTORY
    ]


@pytest.fixture
def stage(redis_client, monkeypatch):
    import task_stage_app as app

    who = {"name": "grok"}
    monkeypatch.setattr(app, "log_fe_error", lambda *_a, **_k: None)
    monkeypatch.setattr(app, "clear_fe_error", lambda *_a, **_k: None)
    inputs = [{"input_id": FACTORY, "graphtype": "cloud"}]
    monkeypatch.setattr(app, "connected_addressed_inputs", lambda _tag, _pin: list(inputs))
    monkeypatch.setattr(app, "connected_model", lambda _tag: who["name"])
    node = app.TaskStage()
    node._member_id = STAGE
    node._when_cabled = False
    node.who = who
    node._start()
    assert node.ensure_listen(5.0)
    try:
        yield node
    finally:
        node.shutdown()


@pytest.fixture
def factory_inbox(redis_client):
    inbox = FieldInbox(redis_client, work_wire.work_channel(FACTORY))
    inbox.listen()
    try:
        yield inbox
    finally:
        inbox.close()


class _Drain:
    """One ``drain`` result, then a clean stop so ``_pump`` can return."""

    def __init__(self, node, exc: BaseException | None) -> None:
        self._node = node
        self._exc = exc
        self.calls = 0

    def drain(self, timeout: float = 0.0) -> list[dict[str, str]]:
        self.calls += 1
        if self.calls == 1 and self._exc is not None:
            raise self._exc
        self._node._stop.set()
        return []


class _CloseOnRead:
    """The read itself is what notices shutdown, then the socket errors."""

    def __init__(self, node, exc: BaseException) -> None:
        self._node = node
        self._exc = exc

    def drain(self, timeout: float = 0.0) -> list[dict[str, str]]:
        self._node._stop.set()
        raise self._exc


@pytest.mark.parametrize(
    "exc",
    [
        ValueError("I/O operation on closed file."),
        OSError(9, "Bad file descriptor"),
    ],
)
def test_a_closed_pubsub_during_shutdown_is_not_logged(monkeypatch, exc) -> None:
    """Closing the socket after stop is the pump leaving, not a bad order."""
    import task_stage_app as app

    logged: list[str] = []
    monkeypatch.setattr(
        app, "log_fe_error", lambda _node, message, *_a, **_k: logged.append(message)
    )
    node = app.TaskStage()
    node._pump(_CloseOnRead(node, exc))  # type: ignore[arg-type]
    assert logged == []


def test_an_unreadable_work_signal_is_still_logged(monkeypatch) -> None:
    import task_stage_app as app

    logged: list[str] = []
    monkeypatch.setattr(
        app, "log_fe_error", lambda _node, message, *_a, **_k: logged.append(message)
    )
    node = app.TaskStage()
    node._pump(_Drain(node, ValueError("order signal must be a JSON object")))  # type: ignore[arg-type]
    assert logged == ["unreadable WORK signal — order signal must be a JSON object"]


def test_a_closed_pubsub_while_running_is_a_lost_link(monkeypatch) -> None:
    import task_stage_app as app

    logged: list[str] = []
    monkeypatch.setattr(
        app, "log_fe_error", lambda _node, message, *_a, **_k: logged.append(message)
    )
    node = app.TaskStage()

    class _Closed:
        def drain(self, timeout: float = 0.0) -> list[dict[str, str]]:
            raise ValueError("I/O operation on closed file.")

    with pytest.raises(ValueError, match="closed file"):
        node._pump(_Closed())  # type: ignore[arg-type]
    assert logged == []


def test_the_release_window_is_about_two_seconds() -> None:
    import task_stage_app as app

    assert app.ARM_SEC == 2.0


@pytest.mark.redis
def test_an_uncabled_when_sends_the_order_on_arrival(
    stage, redis_client, factory_inbox
) -> None:
    stage._when_cabled = False
    _deliver(redis_client, title="Alpha", order_id=work_wire.new_order_id())
    _wait(lambda: _factory_orders(redis_client), message="the factory order")
    (order,) = _factory_orders(redis_client)
    assert order["title"] == "Alpha"
    assert order["who"] == "grok" and order["when"] == "now"
    assert _held_title(stage) is None
    assert factory_inbox.drain(timeout=0.5)


@pytest.mark.redis
def test_a_cabled_when_holds_until_the_pulse_and_reads_the_model_then(
    stage, redis_client, factory_inbox
) -> None:
    stage._when_cabled = True
    _deliver(redis_client, title="Alpha", ref="dev", order_id=work_wire.new_order_id())
    _wait(lambda: _held_title(stage) == "Alpha", message="the held order")
    assert _factory_orders(redis_client) == []
    assert factory_inbox.drain(timeout=0.2) == []

    stage.who["name"] = "composer"
    stage.stamp()

    _wait(lambda: _factory_orders(redis_client), message="the released task")
    (order,) = _factory_orders(redis_client)
    assert order["title"] == "Alpha"
    assert order["ref"] == "dev"
    assert order["who"] == "composer" and order["model"] == "composer"
    assert order["when"] == "now"
    assert _held_title(stage) is None
    assert stage._note == ""


@pytest.mark.redis
def test_a_newer_order_replaces_one_that_has_not_been_sent(
    stage, redis_client, factory_inbox
) -> None:
    stage._when_cabled = True
    _deliver(redis_client, title="Alpha", order_id=work_wire.new_order_id())
    _wait(lambda: _held_title(stage) == "Alpha", message="the first order")
    _deliver(redis_client, title="Beta", ref="feature", order_id=work_wire.new_order_id())
    _wait(lambda: _held_title(stage) == "Beta", message="the replacement")
    assert _factory_orders(redis_client) == []

    stage.stamp()

    _wait(lambda: len(_factory_orders(redis_client)) == 1, message="one task")
    (order,) = _factory_orders(redis_client)
    assert order["title"] == "Beta"
    assert order["ref"] == "feature"
    assert factory_inbox.drain(timeout=0.5)


@pytest.mark.redis
def test_a_when_before_the_order_releases_only_the_next_arrival(
    stage, redis_client, factory_inbox
) -> None:
    stage._when_cabled = True
    stage.stamp()
    assert stage._note == "nothing held"
    assert stage._arm_open()
    assert _factory_orders(redis_client) == []

    _deliver(redis_client, title="Alpha", order_id=work_wire.new_order_id())
    _wait(lambda: _factory_orders(redis_client), message="the armed release")
    (order,) = _factory_orders(redis_client)
    assert order["title"] == "Alpha"
    assert _held_title(stage) is None
    assert not stage._arm_open()

    _deliver(redis_client, title="Beta", order_id=work_wire.new_order_id())
    _wait(lambda: _held_title(stage) == "Beta", message="the next order to wait")
    assert [fields["title"] for fields in _factory_orders(redis_client)] == ["Alpha"]
    assert factory_inbox.drain(timeout=0.5)


@pytest.mark.redis
def test_a_when_with_nothing_held_sends_nothing_and_a_late_order_waits(
    stage, redis_client, factory_inbox
) -> None:
    stage._when_cabled = True
    stage.stamp()
    assert stage._note == "nothing held"
    assert factory_inbox.drain(timeout=0.2) == []
    assert _factory_orders(redis_client) == []

    with stage._lock:
        stage._armed_until = time.monotonic() - 0.01
    _deliver(redis_client, title="Late", order_id=work_wire.new_order_id())
    _wait(lambda: _held_title(stage) == "Late", message="the late order to be held")
    assert stage._note == ""
    assert _factory_orders(redis_client) == []
    assert factory_inbox.drain(timeout=0.2) == []


def _stamp_from_the_frame_thread(stage) -> None:
    """A WHEN arrives off the listener thread, the way a widget callback does."""
    worker = threading.Thread(target=stage.stamp)
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive()


@pytest.mark.redis
def test_either_arrival_order_from_the_frame_thread_sends_one_task(
    stage, redis_client, factory_inbox
) -> None:
    """WHEN and the work order share no Redis call, so either order sends one.

    The listener is blocked in the subscription read. A WHEN on another thread
    used to send on that same client. Each pulse still releases one task, and
    the next order waits.
    """
    stage._when_cabled = True
    sent: list[str] = []
    for index in range(8):
        title = f"order-{index}"
        if index % 2 == 0:
            _deliver(redis_client, title=title, order_id=work_wire.new_order_id())
            _wait(lambda title=title: _held_title(stage) == title, message=title)
            _stamp_from_the_frame_thread(stage)
        else:
            _stamp_from_the_frame_thread(stage)
            assert stage._note == "nothing held"
            _deliver(redis_client, title=title, order_id=work_wire.new_order_id())
        sent.append(title)
        _wait(
            lambda count=index + 1: len(_factory_orders(redis_client)) == count,
            message=f"{index + 1} tasks",
        )
        assert _held_title(stage) is None
    assert sorted(fields["title"] for fields in _factory_orders(redis_client)) == sorted(sent)
    assert len(factory_inbox.drain(timeout=0.5)) == 8

    _deliver(redis_client, title="waiting", order_id=work_wire.new_order_id())
    _wait(lambda: _held_title(stage) == "waiting", message="the extra order to wait")
    assert sorted(fields["title"] for fields in _factory_orders(redis_client)) == sorted(sent)


@pytest.mark.redis
def test_shutdown_closes_the_inbox_after_the_listener_exits(
    redis_client, monkeypatch
) -> None:
    """The pump must not be blocked in ``get_message`` when the socket closes."""
    import task_stage_app as app

    logged: list[str] = []
    monkeypatch.setattr(
        app, "log_fe_error", lambda _node, message, *_a, **_k: logged.append(message)
    )
    monkeypatch.setattr(app, "clear_fe_error", lambda *_a, **_k: None)
    node = app.TaskStage()
    node._member_id = "task-stage-shutdown"
    node._when_cabled = False
    node._start()
    assert node.ensure_listen(5.0)
    thread = node._thread
    assert thread is not None
    inbox = node._inbox
    assert inbox is not None
    real_close = inbox.close
    alive_at_close: list[bool] = []

    def close() -> None:
        alive_at_close.append(thread.is_alive())
        real_close()

    inbox.close = close  # type: ignore[method-assign]
    node.shutdown()
    assert alive_at_close == [False]
    assert logged == []
    assert node._redis is None and node._inbox is None
