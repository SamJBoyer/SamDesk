"""Scheduler board: mode, queue, and WORK pins."""

from __future__ import annotations

import pytest
from samdesk_contracts.cables import pin_tag
from samdesk_contracts.wire import schedule

pytestmark = pytest.mark.canvas


def test_catalog_offers_scheduler(harness) -> None:
    from engine.samdesk_registry import all_fe_specs

    specs = {spec.name: spec for spec in all_fe_specs()}
    assert "scheduler" in specs
    assert specs["scheduler"].native_graph is True
    assert specs["scheduler"].backends == ("scheduler",)


def test_scheduler_hosts_mode_queue_and_work_pins(harness, redis_client) -> None:
    from scheduler_app import list_jobs, set_mode

    node = harness.drop("scheduler")
    assert node.exists("mode")
    assert node.exists("queue")
    assert node.exists("remove")
    assert node.exists("work.in")
    assert node.exists("work.out")
    assert node.exists("stat")
    assert node.get("mode") == schedule.MODE_SERIAL
    assert set_mode(node.tag_prefix, schedule.MODE_PARALLEL) is True
    harness.pump(2)
    assert node.get("mode") == schedule.MODE_PARALLEL
    assert list_jobs(node.tag_prefix) == []


def test_scheduler_cables_between_dispatcher_and_factory(harness) -> None:
    dispatcher = harness.drop("work_dispatcher")
    node = harness.drop("scheduler")
    factory = harness.drop("cloud_factory")
    src = pin_tag(dispatcher.tag_prefix, "work", "out")
    mid_in = pin_tag(node.tag_prefix, "work", "in")
    mid_out = pin_tag(node.tag_prefix, "work", "out")
    dst = pin_tag(factory.tag_prefix, "work", "in")

    harness.board.on_link("graph_editor", (src, mid_in))
    assert harness.board.cables.connected(mid_in)
    harness.board.on_link("graph_editor", (mid_out, dst))
    assert harness.board.cables.connected(dst)
