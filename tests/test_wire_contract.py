"""The CLOUDORDER / CLOUDFINISHED / CLOUDRUN wire format, independent of any GUI.

WorkDispatcher, AutoIntegrate, and CloudFactory write to this family, and all
import it from ``megadesk_contracts.wire.cloud``. Tests assert the canonical
field set so a writer drifting off it fails here.
"""

from __future__ import annotations

import pytest
from conftest import (
    CLOUDFINISHED_CANONICAL_FIELDS,
    CLOUDORDER_CANONICAL_FIELDS,
    CLOUDRUN_CANONICAL_FIELDS,
)
from megadesk_contracts.wire import cloud, factory as factory_wire


CLOUDORDER_SAMPLE = {
    "order_id": "order-1",
    "repo_url": "https://github.com/acme/widgets",
    "title": "add-widget-tests",
    "instructions": "Cover the widget module with tests.",
    "model": "grok-4.6",
    "auto_pr": True,
}


def test_cloudorder_writer_emits_only_canonical_fields() -> None:
    fields = cloud.cloudorder_fields(**CLOUDORDER_SAMPLE)
    assert set(fields) == set(CLOUDORDER_CANONICAL_FIELDS)
    assert all(isinstance(v, str) for v in fields.values()), "Redis takes strings only"


def test_cloudfinished_writer_emits_only_canonical_fields() -> None:
    fields = cloud.cloudfinished_fields(
        order_id="order-1",
        status=cloud.STATUS_ERROR,
        agent_id="bc-fake001",
        pr_url="",
    )
    assert set(fields) == set(CLOUDFINISHED_CANONICAL_FIELDS)
    assert all(isinstance(v, str) for v in fields.values())


def test_cloudrun_writer_emits_only_canonical_fields() -> None:
    fields = cloud.cloudrun_fields(
        order_id="order-1",
        repo_url="https://github.com/acme/widgets",
        title="add-widget-tests",
        status=cloud.STATUS_RUNNING,
        pr_url="https://github.com/acme/widgets/pull/7",
        run_id="run_001",
    )
    assert set(fields) == set(CLOUDRUN_CANONICAL_FIELDS)
    assert all(isinstance(v, str) for v in fields.values())


def test_every_writer_shares_one_definition() -> None:
    """The nodes on this stream family must import the same module."""
    import auto_integrate_app
    import work_dispatcher_app

    assert work_dispatcher_app.CLOUDORDER_CHANNEL == cloud.CLOUDORDER_CHANNEL
    assert work_dispatcher_app.cloudorder_fields is cloud.cloudorder_fields
    assert work_dispatcher_app.publish_cloudorder is cloud.publish_cloudorder
    assert auto_integrate_app.CLOUDORDER_CHANNEL == cloud.CLOUDORDER_CHANNEL
    assert auto_integrate_app.cloudorder_fields is cloud.cloudorder_fields
    assert auto_integrate_app.publish_cloudorder is cloud.publish_cloudorder


def test_cloudorder_signal_round_trips_through_json() -> None:
    from megadesk_contracts.wire.signal import decode_fields, encode_fields

    fields = cloud.cloudorder_fields(**CLOUDORDER_SAMPLE)
    assert decode_fields(encode_fields(fields)) == fields


def test_cloudorder_round_trips_through_the_parser() -> None:
    parsed = cloud.parse_cloudorder(cloud.cloudorder_fields(**CLOUDORDER_SAMPLE))
    assert parsed["repo_url"] == "https://github.com/acme/widgets"
    assert parsed["auto_pr"] is True
    assert parsed["title"] == "add-widget-tests"
    assert parsed["model"] == "grok-4.6"
    assert parsed["pictures"] == []
    assert parsed["ref"] == ""


def test_prompt_payload_stays_a_string_without_pictures() -> None:
    from megadesk_contracts.factory import prompt_payload

    assert prompt_payload("do the work") == "do the work"


def test_pictures_round_trip_on_a_cloudorder() -> None:
    from megadesk_contracts.human_gate import extract_issue_pictures

    urls = [
        "https://github.com/user-attachments/assets/aaaa",
        "https://example.com/mock.png",
    ]
    body = (
        "See ![one](https://github.com/user-attachments/assets/aaaa) "
        'and <img src="https://example.com/mock.png">.'
    )
    assert extract_issue_pictures(body) == urls

    parsed = cloud.parse_cloudorder(
        cloud.cloudorder_fields(**CLOUDORDER_SAMPLE, pictures=urls)
    )
    assert parsed["pictures"] == urls
    assert extract_issue_pictures("no images here") == []


def test_cloudorder_parser_requires_canonical_field_names() -> None:
    fields = cloud.cloudorder_fields(**CLOUDORDER_SAMPLE)
    fields.pop("repo_url")
    with pytest.raises(ValueError):
        cloud.parse_cloudorder(fields)


def test_cloudfinished_requires_agent_id_except_startup_or_cancel() -> None:
    with pytest.raises(ValueError, match="agent_id"):
        cloud.cloudfinished_fields(order_id="order-1", status=cloud.STATUS_ERROR)
    ok = cloud.cloudfinished_fields(
        order_id="order-1", status=cloud.STATUS_STARTUP_ERROR
    )
    assert ok["agent_id"] == ""
    cancelled = cloud.cloudfinished_fields(
        order_id="order-1", status=cloud.STATUS_CANCELLED
    )
    assert cancelled["agent_id"] == ""


def test_cloudrun_rejects_a_status_outside_the_shared_vocabulary() -> None:
    with pytest.raises(ValueError):
        cloud.cloudrun_fields(
            order_id="order-1",
            repo_url="https://github.com/acme/widgets",
            title="add-widget-tests",
            status="almost-done",
        )


def test_cloud_reports_in_the_shared_status_words() -> None:
    assert cloud.RUN_STATUSES is factory_wire.RUN_STATUSES
    assert cloud.STATUS_FINISHED == factory_wire.STATUS_FINISHED
    assert cloud.normalize_status is factory_wire.normalize_status


def test_an_unknown_provider_status_never_reads_as_finished() -> None:
    for word in ("CREATING", "something new", "", "PROVISIONING"):
        assert factory_wire.normalize_status(word) == factory_wire.STATUS_RUNNING
        assert not factory_wire.is_terminal(factory_wire.normalize_status(word))
