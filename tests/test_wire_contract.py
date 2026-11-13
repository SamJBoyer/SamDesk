"""WORK hash + sink PUBLISH, plus CLOUDFINISHED / CLOUDRUN, without a GUI.

Gates write a WORK hash and publish the Redis key on the sink's channel.
CursorCloudFactory's run registry stays in ``wire.cloud``.
"""

from __future__ import annotations

import base64
import sys

import pytest
from conftest import (
    CLOUDFINISHED_CANONICAL_FIELDS,
    CLOUDRUN_CANONICAL_FIELDS,
    WORK_CONTRACT_FIELDS,
)
from samdesk_contracts.wire import cloud, factory as factory_wire, remote, work


WORK_SAMPLE = {
    "order_id": "order-1",
    "repo_url": "https://github.com/acme/widgets",
    "title": "add-widget-tests",
    "instructions": "Cover the widget module with tests.",
    "model": "grok-4.6",
    "auto_pr": True,
    "issue": "41",
    "graphtype": "CursorCloudFactory",
}


def test_work_hash_keeps_extra_keys() -> None:
    fields = work.stringify_work({**WORK_SAMPLE, "custom": "ok"})
    assert {"order_id", "repo_url", "title", "instructions", "model"} <= set(fields)
    assert fields["custom"] == "ok"
    assert all(isinstance(v, str) for v in fields.values())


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
    assert fields["issue"] == ""
    assert fields["repo"] == ""
    assert fields["ref"] == ""
    assert all(isinstance(v, str) for v in fields.values())
    traced = cloud.cloudrun_fields(
        order_id="order-1",
        repo_url="https://github.com/acme/widgets",
        title="add-widget-tests",
        status=cloud.STATUS_RUNNING,
        issue="#41",
        repo="acme/widgets",
    )
    assert traced["issue"] == "41"
    assert traced["repo"] == "acme/widgets"
    assert cloud.parse_cloudrun(traced)["issue"] == "41"


def test_remoterun_adds_the_machine_and_keeps_cloudfinished() -> None:
    fields = remote.remoterun_fields(
        order_id="order-1",
        repo_url="https://github.com/acme/widgets",
        title="add-widget-tests",
        status=remote.STATUS_RUNNING,
        machine="devbox",
        run_id="run_001",
    )
    assert set(fields) == set(CLOUDRUN_CANONICAL_FIELDS) | {"machine"}
    assert fields["machine"] == "devbox"
    assert fields["issue"] == ""
    traced = remote.remoterun_fields(
        order_id="order-1",
        repo_url="https://github.com/acme/widgets",
        title="add-widget-tests",
        status=remote.STATUS_RUNNING,
        machine="devbox",
        issue="41",
        repo="acme/widgets",
    )
    assert traced["issue"] == "41"
    assert traced["repo"] == "acme/widgets"
    assert remote.parse_remoterun(traced)["issue"] == "41"
    assert remote.cloudrun_key("bc-1") == "REMOTERUN:bc-1"
    assert remote.parse_remoterun(fields)["machine"] == "devbox"
    assert remote.cloudfinished_fields is cloud.cloudfinished_fields
    with pytest.raises(ValueError):
        remote.remoterun_fields(
            order_id="order-1",
            repo_url="https://github.com/acme/widgets",
            title="add-widget-tests",
            status=remote.STATUS_RUNNING,
            machine="",
        )


def test_every_writer_shares_one_definition() -> None:
    import merge_resolver_app
    import test_dispatcher_app
    import ticket_dispatcher_app
    from samdesk_ui import cables as ui_cables

    # Every gate that publishes WORK. Modules come from the node folders that
    # conftest puts on sys.path.
    for gate in (ticket_dispatcher_app, merge_resolver_app, test_dispatcher_app):
        assert gate.dispatch_to_connected_sinks is ui_cables.dispatch_to_connected_sinks, gate.__name__


def test_work_reference_round_trips_through_json() -> None:
    from samdesk_contracts.wire.signal import decode_fields, encode_fields

    ref = work.work_ref_fields(key=work.work_key("order-1"))
    assert decode_fields(encode_fields(ref)) == ref
    assert work.parse_work_ref(ref) == "WORK:order-1"


def test_cloud_order_from_work_accepts_repo_alias() -> None:
    parsed = work.cloud_order_from_work(
        work.stringify_work({**WORK_SAMPLE, "repo": WORK_SAMPLE["repo_url"]})
    )
    assert parsed["repo_url"] == "https://github.com/acme/widgets"
    assert parsed["auto_pr"] is True
    assert parsed["title"] == "add-widget-tests"
    assert parsed["model"] == "grok-4.6"
    assert parsed["pictures"] == []
    assert parsed["ref"] == ""
    assert parsed["graphtype"] == "CursorCloudFactory"


def test_prompt_payload_stays_a_string_without_pictures() -> None:
    from samdesk_contracts.factory import prompt_payload

    assert prompt_payload("do the work") == "do the work"


def test_prompt_payload_inlines_picture_bytes() -> None:
    from samdesk_contracts.factory import prompt_payload
    from samdesk_contracts.human_gate import IssuePicture

    from cursor_sdk import SDKImage, UserMessage

    png = b"\x89PNG\r\n\x1a\n"
    payload = prompt_payload("look", [IssuePicture(data=png, mime_type="image/png")])
    # With cursor_sdk installed (it is a node dependency) the payload is a
    # UserMessage whose image carries the bytes inline, base64-encoded.
    assert isinstance(payload, UserMessage)
    assert payload.text == "look"
    assert len(payload.images) == 1
    image = payload.images[0]
    assert isinstance(image, SDKImage)
    assert image.url is None
    assert image.mime_type == "image/png"
    assert image.data == base64.b64encode(png).decode("ascii")


def test_prompt_payload_falls_back_to_a_dict_without_cursor_sdk(monkeypatch) -> None:
    from samdesk_contracts.factory import prompt_payload
    from samdesk_contracts.human_gate import IssuePicture

    # ``None`` in sys.modules makes ``from cursor_sdk import ...`` raise ImportError.
    monkeypatch.setitem(sys.modules, "cursor_sdk", None)
    png = b"\x89PNG\r\n\x1a\n"
    payload = prompt_payload(
        "look",
        [
            IssuePicture(data=png, mime_type="image/png"),
            "https://example.com/mock.png",
        ],
    )
    assert payload == {
        "text": "look",
        "images": [
            {"data": base64.b64encode(png).decode("ascii"), "mime_type": "image/png"},
            {"url": "https://example.com/mock.png"},
        ],
    }


def test_pictures_round_trip_on_a_work_hash() -> None:
    from samdesk_contracts.human_gate import extract_issue_pictures

    urls = [
        "https://github.com/user-attachments/assets/aaaa",
        "https://example.com/mock.png",
    ]
    body = (
        "See ![one](https://github.com/user-attachments/assets/aaaa) "
        'and <img src="https://example.com/mock.png">.'
    )
    assert extract_issue_pictures(body) == urls

    parsed = work.cloud_order_from_work(
        work.stringify_work({**WORK_SAMPLE, "pictures": urls})
    )
    assert parsed["pictures"] == urls
    assert extract_issue_pictures("no images here") == []


def test_cloud_order_from_work_requires_the_fields_it_launches_with() -> None:
    fields = work.stringify_work(WORK_SAMPLE)
    fields.pop("repo_url")
    with pytest.raises(ValueError):
        work.cloud_order_from_work(fields)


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


def test_cloudrun_parse_tolerates_a_hash_from_before_issue_tracking() -> None:
    fields = cloud.cloudrun_fields(
        order_id="order-1",
        repo_url="https://github.com/acme/widgets",
        title="add-widget-tests",
        status=cloud.STATUS_RUNNING,
    )
    fields.pop("issue")
    fields.pop("repo")
    fields.pop("ref")
    parsed = cloud.parse_cloudrun(fields)
    assert parsed["issue"] == ""
    assert parsed["repo"] == ""
    assert parsed["ref"] == ""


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
