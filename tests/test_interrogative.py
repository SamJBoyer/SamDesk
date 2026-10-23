"""Who / what / when / where / why, without a canvas."""

from __future__ import annotations

from types import SimpleNamespace

from model_app import catalog_entries
from samdesk_contracts.wire.factory import format_model, model_selection
from work_stage_app import WHEN_NOW, assemble_package


def _model(model_id: str, *, variants=(), parameters=()):
    return SimpleNamespace(id=model_id, variants=variants, parameters=parameters)


def _variant(*params, display_name: str = ""):
    return SimpleNamespace(
        params=[SimpleNamespace(id=key, value=value) for key, value in params],
        display_name=display_name,
    )


def _parameter(param_id: str, *values: str):
    return SimpleNamespace(
        id=param_id,
        values=[SimpleNamespace(value=value) for value in values],
    )


def test_catalog_expands_variants_with_parameters() -> None:
    models = [
        _model(
            "grok-4.7",
            variants=(
                _variant(),
                _variant(("effort", "xhigh")),
            ),
        )
    ]
    assert catalog_entries(models) == ["grok-4.7", "grok-4.7 effort=xhigh"]


def test_catalog_expands_a_single_parameter_axis_when_there_are_no_variants() -> None:
    models = [_model("claude-opus-5-5", parameters=(_parameter("effort", "high", "xhigh"),))]
    assert catalog_entries(models) == [
        "claude-opus-5-5",
        "claude-opus-5-5 effort=high",
        "claude-opus-5-5 effort=xhigh",
    ]


def test_model_wire_round_trips_into_an_sdk_selection() -> None:
    text = format_model("grok-4.7", [("effort", "xhigh")])
    assert text == "grok-4.7 effort=xhigh"
    assert model_selection(text) == {
        "id": "grok-4.7",
        "params": [{"id": "effort", "value": "xhigh"}],
    }
    assert model_selection("composer-2.5") == "composer-2.5"
    assert model_selection("not a selection") == "not a selection"


def test_assemble_package_drops_a_model_the_gate_no_longer_sends() -> None:
    fields = {
        "order_id": "o-1",
        "repo_url": "https://github.com/acme/widgets",
        "title": "add tests",
        "instructions": "Cover the widget.",
        "pictures": "https://example.com/shot.png",
        "issue": "41",
        "model": "grok-4.7",
        "sink_id": "stage-1",
    }
    package = assemble_package(
        fields,
        who="claude-opus-5-5 effort=xhigh",
        what="https://github.com/acme/other",
        where="cloud_factory",
        graphtype="cloud_factory",
    )
    assert package["who"] == "claude-opus-5-5 effort=xhigh"
    assert package["model"] == package["who"]
    assert package["what"] == "https://github.com/acme/other"
    assert package["repo_url"] == package["what"]
    assert package["when"] == WHEN_NOW
    assert package["where"] == "cloud_factory"
    assert package["why"] == "Cover the widget."
    assert package["instructions"] == package["why"]
    assert package["pictures"] == fields["pictures"]
    assert package["order_id"] == "o-1"


def test_assemble_package_keeps_the_request_repo_when_git_is_silent() -> None:
    package = assemble_package(
        {"repo_url": "https://github.com/acme/widgets", "instructions": "do it"},
        who="",
        what="",
        where="cloud_remote",
        graphtype="cloud_remote",
    )
    assert "model" not in package
    assert package["who"] == ""
    assert package["what"] == "https://github.com/acme/widgets"
    assert package["why"] == "do it"
    assert package["when"] == "now"
