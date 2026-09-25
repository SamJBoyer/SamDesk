"""Local pub/sub: the in-process bus panels and FEs use instead of Redis."""

from __future__ import annotations

import threading

import pytest
from megadesk_contracts import pubsub
from megadesk_contracts.panel import CENTER, Panel
from megadesk_contracts.pubsub import LocalPubSub


@pytest.fixture(autouse=True)
def _unbound():
    pubsub.bind_pubsub(None)
    yield
    pubsub.bind_pubsub(None)


def test_publish_with_no_subscriber_is_dropped() -> None:
    bus = LocalPubSub()
    assert bus.publish("CH", {"a": "1"}) == 0
    heard: list[dict] = []
    bus.subscribe("CH", heard.append)
    assert bus.drain() == 0
    assert heard == []


def test_delivery_waits_for_drain() -> None:
    bus = LocalPubSub()
    heard: list[dict] = []
    bus.subscribe("CH", heard.append)

    assert bus.publish("CH", {"a": "1"}) == 1
    assert heard == []
    assert bus.pending() == 1

    assert bus.drain() == 1
    assert heard == [{"a": "1"}]
    assert bus.pending() == 0


def test_a_subscriber_only_sees_later_messages() -> None:
    bus = LocalPubSub()
    early: list[dict] = []
    late: list[dict] = []
    bus.subscribe("CH", early.append)
    bus.publish("CH", {"n": "1"})
    bus.subscribe("CH", late.append)
    bus.publish("CH", {"n": "2"})
    bus.drain()

    assert early == [{"n": "1"}, {"n": "2"}]
    assert late == [{"n": "2"}]


def test_each_subscriber_gets_its_own_copy() -> None:
    bus = LocalPubSub()
    fields = {"n": "1"}
    seen: list[dict] = []

    def mutate(message: dict) -> None:
        message["n"] = "mutated"

    bus.subscribe("CH", mutate)
    bus.subscribe("CH", seen.append)
    bus.publish("CH", fields)
    fields["n"] = "publisher changed it"
    bus.drain()

    assert seen == [{"n": "1"}]


def test_a_handler_publish_waits_for_the_next_drain() -> None:
    bus = LocalPubSub()
    heard: list[str] = []

    def echo(message: dict) -> None:
        heard.append(message["n"])
        if message["n"] == "ping":
            bus.publish("CH", {"n": "pong"})

    bus.subscribe("CH", echo)
    bus.publish("CH", {"n": "ping"})

    assert bus.drain() == 1
    assert heard == ["ping"]
    assert bus.drain() == 1
    assert heard == ["ping", "pong"]


def test_a_failing_handler_does_not_stop_the_rest(caplog) -> None:
    bus = LocalPubSub()
    heard: list[dict] = []

    def broken(_message: dict) -> None:
        raise RuntimeError("boom")

    bus.subscribe("CH", broken, owner="broken")
    bus.subscribe("CH", heard.append)
    bus.publish("CH", {"n": "1"})

    with caplog.at_level("ERROR", logger="megadesk.pubsub"):
        bus.drain()
    assert heard == [{"n": "1"}]
    assert "broken" in caplog.text


def test_unsubscribe_drops_queued_messages() -> None:
    bus = LocalPubSub()
    heard: list[dict] = []
    sub = bus.subscribe("CH", heard.append)
    bus.publish("CH", {"n": "1"})
    sub.close()

    assert bus.pending() == 0
    assert bus.drain() == 0
    assert heard == []
    assert bus.numsub("CH") == 0


def test_unsubscribe_owner_drops_every_channel_it_holds() -> None:
    bus = LocalPubSub()
    kept: list[dict] = []
    bus.subscribe("A", lambda _m: None, owner="panel")
    bus.subscribe("B", lambda _m: None, owner="panel")
    bus.subscribe("B", kept.append, owner="other")

    assert bus.unsubscribe_owner("panel") == 2
    assert bus.numsub("A") == 0
    assert bus.numsub("B") == 1
    assert bus.publish("B", {"n": "1"}) == 1
    bus.drain()
    assert kept == [{"n": "1"}]


def test_threads_publish_and_the_drainer_delivers() -> None:
    bus = LocalPubSub()
    heard: list[str] = []
    bus.subscribe("CH", lambda m: heard.append(m["n"]))

    def worker(start: int) -> None:
        for i in range(start, start + 100):
            bus.publish("CH", {"n": str(i)})

    threads = [threading.Thread(target=worker, args=(k * 100,)) for k in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert bus.drain() == 400
    assert sorted(heard, key=int) == [str(i) for i in range(400)]


def test_module_helpers_need_a_bound_bus() -> None:
    assert pubsub.publish("CH", {"n": "1"}) == 0
    assert pubsub.subscribe("CH", lambda _m: None) is None

    bus = LocalPubSub()
    pubsub.bind_pubsub(bus)
    heard: list[dict] = []
    sub = pubsub.subscribe("CH", heard.append, owner="me")
    assert sub is not None and sub.owner == "me"
    assert pubsub.publish("CH", {"n": "1"}) == 1
    bus.drain()
    assert heard == [{"n": "1"}]


def test_a_panel_subscribes_under_its_own_id() -> None:
    class Probe(Panel):
        panel_id = "probe"
        slot = CENTER
        tag = "probe"

    bus = LocalPubSub()
    pubsub.bind_pubsub(bus)
    panel = Probe()
    heard: list[dict] = []
    sub = panel.subscribe("CH", heard.append)

    assert sub is not None and sub.owner == "probe"
    assert panel.publish("CH", {"n": "1"}) == 1
    bus.drain()
    assert heard == [{"n": "1"}]
    assert bus.unsubscribe_owner("probe") == 1
