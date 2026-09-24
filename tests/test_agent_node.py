"""Agent / Squad: compact FE-only teammates woken by WILDCARD, done by WILDCARD.

A board of a dozen of these has to read as a crew rather than clutter, so the
last scenario opens `Graphs/crew.json` and leaves a screenshot behind for a
human to judge. See [`Docs/integration_testing.md`](../Docs/integration_testing.md).
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import dearpygui.dearpygui as dpg
import pytest
from megadesk_contracts.cables import pin_tag
from megadesk_contracts.zoom import scaled_size

pytestmark = pytest.mark.canvas

ROOT = Path(__file__).resolve().parent.parent
PARAMETER_NAMES = (
    "AGENT_NAME",
    "AGENT_LABEL",
    "AVATAR_SHAPE",
    "AVATAR_COLOR",
    "SQUAD_SIZE",
)
AGENT_SUFFIXES = (
    "face",
    "name",
    "label",
    "lamp",
    "lamp_dot",
    "tokens",
    "wildcard.in",
    "wildcard.out",
)
SQUAD_SUFFIXES = (
    "faces",
    "name",
    "label",
    "count",
    "lamp",
    "lamp_dot",
    "tokens",
    "wildcard.in",
    "wildcard.out",
)
FACE_SIZE = 64
WAKE_TICK = 0.5
WAKE_TICK_LIMIT = 20


@pytest.fixture(autouse=True)
def _keep_graph_pointer(tmp_path, monkeypatch):
    """Opening a graph must not repoint the worktree's ``Graphs/CURRENT``."""
    import engine.graph_model as graph_model

    monkeypatch.setattr(graph_model, "GRAPHS_DIR", tmp_path / "Graphs")


def _link_wildcard(harness, source, sink) -> None:
    src = pin_tag(source.tag_prefix, "wildcard", "out")
    dst = pin_tag(sink.tag_prefix, "wildcard", "in")
    harness.engine.on_link("graph_editor", (src, dst))


def _out_value(harness, driver) -> float:
    raw = harness.engine.cables.values.get(
        pin_tag(driver.tag_prefix, "wildcard", "out")
    )
    try:
        return float(raw or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _run_to_done(harness, module, driver):
    """Advance bus time until this node's faked run finishes.

    Returns the states, token counts, and WILDCARD out magnitudes seen after
    each tick, newest last.
    """
    states: list[str] = []
    tokens: list[int] = []
    pulses: list[float] = []
    for _ in range(WAKE_TICK_LIMIT):
        harness.engine.cables.tick(WAKE_TICK)
        report = module.status(driver.tag_prefix)
        states.append(str(report.get("state")))
        tokens.append(int(report.get("tokens") or 0))
        pulses.append(_out_value(harness, driver))
        if states[-1] != "working":
            break
    return states, tokens, pulses


def _set_zoom(harness, zoom: float) -> None:
    """Put the board at ``zoom``.

    The engine only exposes ``zoom_by`` (one wheel notch at a time), so the
    test sets the canonical zoom fields and runs the same hooks ``zoom_by``
    runs for hosted FEs.
    """
    harness.engine.zoom = zoom
    harness.engine.cables.zoom = zoom
    for member in harness.model.members.values():
        harness.engine.apply_member_view(member)
    harness.engine.cables.apply_zoom_hooks(zoom)


def _write_graph(path: Path, members: list[dict]) -> Path:
    """Write a one-shot graph file in the shape of ``Graphs/default.json``."""
    records = {}
    for spec in members:
        member_id = str(uuid.uuid4())
        node_name = spec["node_name"]
        records[member_id] = {
            "member_id": member_id,
            "type": "megadesk",
            "nickname": node_name,
            "node_name": node_name,
            "position": [float(spec.get("x", 0.0)), float(spec.get("y", 0.0))],
            "parameters": dict(spec.get("parameters") or {}),
            "data": {
                "width": float(spec.get("width", 200.0)),
                "height": float(spec.get("height", 120.0)),
                "node_name": node_name,
            },
        }
    path.write_text(
        json.dumps({"members": records, "connections": []}, indent=2),
        encoding="utf-8",
    )
    return path


# --- A1 -----------------------------------------------------------------


def test_catalog_offers_agent_and_squad(harness) -> None:
    from engine.megadesk_registry import all_fe_specs

    specs = {spec.name: spec for spec in all_fe_specs()}
    assert "agent" in specs
    assert "squad" in specs
    for name in ("agent", "squad"):
        assert specs[name].native_graph is True
        assert specs[name].backends == ()
        assert specs[name].parameters == PARAMETER_NAMES


# --- A2 -----------------------------------------------------------------


def test_agent_hosts_a_face_a_lamp_and_wildcard_pins(harness) -> None:
    import agent_app

    agent = harness.drop("agent")
    missing = [suffix for suffix in AGENT_SUFFIXES if not agent.exists(suffix)]
    assert not missing, f"missing widgets {missing}; have {agent.suffixes()}"

    report = agent_app.status(agent.tag_prefix)
    assert report["state"] == "sleeping"
    assert report["tokens"] == 0


# --- A3 -----------------------------------------------------------------


def test_graph_parameters_name_the_agent(harness, tmp_path) -> None:
    import agent_app

    path = _write_graph(
        tmp_path / "one_agent.json",
        [
            {
                "node_name": "agent",
                "x": 80.0,
                "y": 60.0,
                "parameters": {
                    "AGENT_NAME": "Custodian",
                    "AGENT_LABEL": "specialist",
                    "AVATAR_SHAPE": "hex",
                    "AVATAR_COLOR": "teal",
                },
            }
        ],
    )
    harness.load_graph(path)
    driver = harness.driver_for("agent")

    assert driver.get("name") == "Custodian"
    assert driver.get("label") == "SPECIALIST"

    report = agent_app.status(driver.tag_prefix)
    assert report["name"] == "Custodian"
    assert report["shape"] == "hex"
    assert report["color"] == "teal"

    live = harness.model.members[driver.member_id].read_live_parameters()
    assert live["AGENT_NAME"] == "Custodian"
    assert live["AGENT_LABEL"] == "specialist"
    assert live["AVATAR_SHAPE"] == "hex"
    assert live["AVATAR_COLOR"] == "teal"


# --- A4 -----------------------------------------------------------------


def test_wake_works_then_emits_done_and_settles(harness) -> None:
    import agent_app

    agent = harness.drop("agent")
    agent_app.wake(agent.tag_prefix)
    assert agent_app.status(agent.tag_prefix)["state"] == "working"

    states, tokens, pulses = _run_to_done(harness, agent_app, agent)

    assert max(pulses) > 0, f"no WILDCARD done pulse in {len(states)} ticks"
    assert states[-1] != "working", f"still working after {len(states)} ticks"
    assert states[-1] in {"sleeping", "attention"}
    assert max(tokens) > 0


# --- A5 -----------------------------------------------------------------


def test_incoming_wildcard_wakes_the_agent(harness) -> None:
    import agent_app

    pulse = harness.drop("pulse")
    agent = harness.drop("agent")
    _link_wildcard(harness, pulse, agent)
    assert harness.engine.cables.connected(
        pin_tag(agent.tag_prefix, "wildcard", "in")
    )

    pulse.click("pulse")
    assert agent_app.status(agent.tag_prefix)["state"] == "working"


# --- A6 -----------------------------------------------------------------


def test_a_finished_agent_wakes_the_next_one(harness) -> None:
    import agent_app

    first = harness.drop("agent")
    second = harness.drop("agent")
    _link_wildcard(harness, first, second)

    agent_app.wake(first.tag_prefix)
    states, _tokens, _pulses = _run_to_done(harness, agent_app, first)
    assert states[-1] != "working", f"first agent never finished: {states}"

    assert agent_app.status(second.tag_prefix)["state"] == "working"


# --- A7 -----------------------------------------------------------------


def test_wildcard_in_refuses_a_git_source(harness) -> None:
    agent = harness.drop("agent")
    git = harness.drop("git")
    git_out = pin_tag(git.tag_prefix, "git", "out")
    wildcard_in = pin_tag(agent.tag_prefix, "wildcard", "in")

    before = len(harness.engine.cables.links)
    harness.engine.on_link("graph_editor", (git_out, wildcard_in))
    assert len(harness.engine.cables.links) == before
    assert not harness.engine.cables.connected(wildcard_in)
    assert "blocked" in harness.engine.cables.last_note


# --- A8 -----------------------------------------------------------------


@pytest.mark.parametrize("zoom", [0.5, 1.6])
def test_agent_face_scales_with_zoom(harness, zoom) -> None:
    import agent_app

    agent = harness.drop("agent")
    _set_zoom(harness, zoom)
    harness.pump(3)

    config = dpg.get_item_configuration(agent.tag("face"))
    assert config["width"] == scaled_size(FACE_SIZE, zoom)
    assert isinstance(agent_app.status(agent.tag_prefix), dict)


# --- A9 -----------------------------------------------------------------


def test_squad_hosts_a_huddle_and_wakes(harness) -> None:
    import squad_app

    squad = harness.drop("squad")
    missing = [suffix for suffix in SQUAD_SUFFIXES if not squad.exists(suffix)]
    assert not missing, f"missing widgets {missing}; have {squad.suffixes()}"
    assert str(squad.get("count")).endswith("agents")

    report = squad_app.status(squad.tag_prefix)
    assert report["state"] == "sleeping"
    assert report["tokens"] == 0

    squad_app.wake(squad.tag_prefix)
    assert squad_app.status(squad.tag_prefix)["state"] == "working"


# --- A10 ----------------------------------------------------------------


def test_crew_graph_seats_a_legible_board(harness, tmp_path) -> None:
    # Deleting a member saves the open graph, and teardown deletes every
    # member — so the demo board is opened through a copy, not in place.
    source = ROOT / "Graphs" / "crew.json"
    board = tmp_path / "crew.json"
    board.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")

    harness.load_graph(board)
    harness.pump(10)

    drivers = harness.drivers()
    assert len(harness.model.members) >= 12
    unhosted = [d.node_name for d in drivers if not d.is_hosted()]
    assert not unhosted, f"members that never hosted: {unhosted}"
    assert any(d.node_name == "squad" for d in drivers)
    assert len(harness.engine.cables.links) >= 8

    shot = harness.screenshot("crew")
    assert shot.exists()


# --- A11 ----------------------------------------------------------------


def test_closing_an_agent_cleans_up(harness) -> None:
    import agent_app

    agent = harness.drop("agent")
    prefix = agent.tag_prefix

    agent.close()

    assert not agent.is_hosted()
    assert prefix not in harness.engine.cables.hooks
    assert agent_app.status(prefix) == {}
