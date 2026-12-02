"""The canvas as a viewer of the selected graph's runner (#504).

Every test here boots the operator board (``viewer=True``) against a real
Supervisor that runs the real runner module (``runner_stack`` /
``runner_canvas`` in ``conftest.py``), on the fenced test Redis. The board runs
no node logic: views bind to member snapshots, clicks are ``RUNNER:ACTION``
requests, and design edits are design commands the runner applies and
persists.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from samdesk_contracts.runner import protocol as rp

from conftest import wait_for

pytestmark = pytest.mark.canvas


def record(member_id: str, node_name: str, x: float = 40.0, y: float = 40.0, **extra) -> dict:
    return {
        "type": "samdesk",
        "member_id": member_id,
        "node_name": node_name,
        "position": [x, y],
        **extra,
    }


def conn(src: str, src_pin: str, dst: str, dst_pin: str, kind: str) -> dict:
    return {
        "src": {"member_id": src, "name": src_pin, "role": "out"},
        "dst": {"member_id": dst, "name": dst_pin, "role": "in"},
        "kind": kind,
    }


def pulse_graph(seconds: str = "0.2", on: str = "1") -> dict:
    return {
        "members": {
            "p1": record("p1", "Pulse", parameters={"TIMER_SEC": seconds, "TIMER_ON": on}),
        },
        "connections": [],
    }


def file_document(stack, name: str) -> dict:
    return json.loads((stack.graphs / f"{name}.json").read_text(encoding="utf-8"))


def stream_len(client, key: str) -> int:
    try:
        return int(client.xlen(key))
    except Exception:  # noqa: BLE001
        return 0


def binding_of(canvas, member_id: str):
    from samdesk_ui.runner_view import RunnerBinding

    hooks = canvas.board.cables.hooks.get(f"samdesk::{member_id}")
    assert hooks is not None, f"no view hooks for {member_id}"
    owner = getattr(hooks.evaluate, "__self__", None)
    assert isinstance(owner, RunnerBinding), owner
    return owner


# --- attaching ----------------------------------------------------------------------


def test_the_board_views_the_runner_and_hosts_no_model(runner_canvas, runner_stack, monkeypatch) -> None:
    import samdesk_ui.hosted_model as hosted_model

    built: list[str] = []
    real = hosted_model.HostedModel.__init__

    def refuse(self, model_cls, **kwargs):  # pragma: no cover - fails the test if reached
        built.append(model_cls.__name__)
        real(self, model_cls, **kwargs)

    monkeypatch.setattr(hosted_model.HostedModel, "__init__", refuse)
    document = pulse_graph()
    document["members"]["m1"] = record("m1", "Model", 500)
    canvas = runner_canvas("view", document)

    assert set(canvas.model.members) == {"p1", "m1"}
    assert not built, f"the canvas hosted models itself: {built}"
    pulse = binding_of(canvas, "p1")
    assert pulse.remote and pulse.graph == "view"
    # The runner's timer runs; the view draws its count from member events.
    first = int(pulse.state()["pulses"])
    canvas.wait_until(lambda: int(pulse.state()["pulses"]) >= first + 2, timeout=10)
    assert canvas.board.viewed_graph() == "view"
    assert canvas.engine.panel("canvas").viewed_graph() == "view"


def test_a_click_is_an_action_request_and_the_view_follows_the_snapshot(runner_canvas, runner_stack) -> None:
    canvas = runner_canvas("view", pulse_graph(on="0"))
    pulse = canvas.driver_for("Pulse")
    before = int(runner_stack.member("view", pulse.member_id).state["pulses"])
    t0 = time.monotonic()
    pulse.click("pulse")
    assert time.monotonic() - t0 < 0.2, "a click must not wait for the runner"
    canvas.settle()
    assert int(runner_stack.member("view", pulse.member_id).state["pulses"]) == before + 1
    assert int(binding_of(canvas, pulse.member_id).state()["pulses"]) == before + 1
    # Arming the timer through the view is the set_timer input on the runner.
    pulse.set("timer_on", True)
    canvas.settle()
    snap = runner_stack.member("view", pulse.member_id)
    assert snap.state["timer_on"] is True
    assert snap.parameters["TIMER_ON"] in {"1", "true", "True"}


# --- design commands -----------------------------------------------------------------


def test_drop_cable_move_and_delete_are_design_commands(runner_canvas, runner_stack) -> None:
    canvas = runner_canvas("design", pulse_graph(on="0"))
    client = runner_stack.client
    design = rp.design_stream("design")
    model_node = canvas.drop("Model")
    assert model_node.member_id in runner_stack.state("design").document["members"]
    # The runner wrote the file; the canvas never does.
    assert model_node.member_id in file_document(runner_stack, "design")["members"]

    pulse = canvas.driver_for("Pulse")
    second = canvas.drop("Pulse")
    from samdesk_ui.cables import pin_tag

    canvas.board.on_link(
        "graph_editor", (pin_tag(pulse.tag_prefix, "when", "out"), pin_tag(second.tag_prefix, "when", "in"))
    )
    canvas.settle()
    cables = runner_stack.state("design").document["connections"]
    assert any(
        c["src"]["member_id"] == pulse.member_id and c["dst"]["member_id"] == second.member_id for c in cables
    )
    assert len(canvas.board.cables.links) == 1, "the cable appears from the design event"

    # A pulse on the first now fires the second in the runner (the cable is live there).
    before = int(runner_stack.member("design", second.member_id).state["pulses"])
    pulse.click("pulse")
    assert wait_for(
        lambda: int(runner_stack.member("design", second.member_id).state["pulses"]) == before + 1, 5
    )

    # Cut the cable.
    (item,) = list(canvas.board.cables.links)
    canvas.board.on_delink("graph_editor", item)
    canvas.settle()
    assert runner_stack.state("design").document["connections"] == []
    assert not canvas.board.cables.links

    # Move (a settled drag) is ``place``.
    canvas.board.move_members({second.member_id: (333.0, 222.0)})
    canvas.settle()
    assert runner_stack.state("design").document["members"][second.member_id]["position"] == [333.0, 222.0]

    # Delete is ``remove_member``.
    canvas.board.delete_members([model_node.member_id])
    canvas.settle()
    assert model_node.member_id not in canvas.model.members
    assert model_node.member_id not in runner_stack.state("design").document["members"]
    assert stream_len(client, design) >= 5


def test_save_is_a_design_command_and_viewing_writes_no_file(runner_canvas, runner_stack) -> None:
    canvas = runner_canvas("saved", pulse_graph(on="0"))
    path = runner_stack.graphs / "saved.json"
    before = path.stat().st_mtime_ns
    canvas.pump(10)
    assert path.stat().st_mtime_ns == before, "viewing must not write the graph file"
    canvas.board.save_graph()
    canvas.settle()
    assert path.stat().st_mtime_ns != before


# --- switching the view -------------------------------------------------------------


def test_switching_the_view_starts_and_stops_nothing(runner_canvas, runner_stack) -> None:
    """The view switch leaves a running graph's timers and factory back-end alone."""
    from samdesk_contracts.node_runtime import pid_is_alive
    from samdesk_contracts.supervisor_client import RUNNINGNODES_PREFIX

    alpha = pulse_graph(seconds="0.1")
    alpha["members"]["f1"] = record("f1", "CursorCloudFactory", 500)
    client = runner_stack.client
    runner_stack.start("beta", pulse_graph(on="0"))
    canvas = runner_canvas("alpha", alpha)

    def factory_backend() -> dict:
        for key in client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*"):
            fields = client.hgetall(key)
            if "f1" in str(fields.get("parameters") or ""):
                return fields
        return {}

    assert wait_for(lambda: bool(factory_backend()), 20), "the runner did not ensure the factory back-end"
    backend = factory_backend()
    lifecycle_before = stream_len(client, rp.LIFECYCLE_STREAM)
    kills_before = stream_len(client, "SUPERVISOR:KILLREQUEST")
    alpha_runner = client.hget(rp.heartbeat_key("alpha"), "runner_id")

    canvas.view_graph("beta")
    assert canvas.board.viewed_graph() == "beta"
    assert set(canvas.model.members) == {"p1"}
    pulses = int(runner_stack.member("alpha", "p1").state["pulses"])
    canvas.pump(5)
    # alpha's timer keeps running while beta is viewed.
    assert wait_for(lambda: int(runner_stack.member("alpha", "p1").state["pulses"]) >= pulses + 3, 10)
    # Its factory back-end is the same process, still alive.
    after = factory_backend()
    assert after.get("unique_id") == backend.get("unique_id")
    assert pid_is_alive(int(after.get("PID") or 0))
    # Nothing was sent: no lifecycle request, no kill, same runner.
    assert stream_len(client, rp.LIFECYCLE_STREAM) == lifecycle_before
    assert stream_len(client, "SUPERVISOR:KILLREQUEST") == kills_before
    assert client.hget(rp.heartbeat_key("alpha"), "runner_id") == alpha_runner
    assert client.smembers(rp.GRAPHS_KEY) == {"alpha", "beta"}

    # And back: the board re-attaches to alpha with both members.
    canvas.view_graph("alpha")
    assert set(canvas.model.members) == {"p1", "f1"}
    assert stream_len(client, rp.LIFECYCLE_STREAM) == lifecycle_before


def test_deleting_a_factory_node_is_remove_member_not_a_kill(runner_canvas, runner_stack) -> None:
    from samdesk_contracts.supervisor_client import RUNNINGNODES_PREFIX

    document = {"members": {"f1": record("f1", "CursorCloudFactory")}, "connections": []}
    client = runner_stack.client
    canvas = runner_canvas("fac", document)

    def backends() -> list[dict]:
        return [client.hgetall(k) for k in client.scan_iter(match=f"{RUNNINGNODES_PREFIX}*")]

    assert wait_for(lambda: len(backends()) == 1, 20)
    kills = stream_len(client, "SUPERVISOR:KILLREQUEST")
    canvas.board.delete_members(["f1"])
    canvas.settle()
    assert "f1" not in canvas.model.members
    assert wait_for(lambda: not backends(), 15), "the runner did not release the back-end"
    assert stream_len(client, "SUPERVISOR:KILLREQUEST") == kills


# --- not running ---------------------------------------------------------------------


def test_viewing_a_graph_that_is_not_running_says_so_and_runs_nothing(runner_canvas, runner_stack) -> None:
    canvas = runner_canvas("idle", pulse_graph(), start=False)
    viewer = canvas.board.viewer
    canvas.wait_until(lambda: viewer.liveness == "not running", timeout=10)
    assert "is not running" in viewer.banner()
    assert not canvas.model.members
    assert stream_len(runner_stack.client, rp.LIFECYCLE_STREAM) == 0
    # Started from elsewhere (the graphs tab), the board attaches by itself.
    runner_stack.start("idle", write=False)
    canvas.wait_attached()
    assert set(canvas.model.members) == {"p1"}
    canvas.wait_until(lambda: viewer.banner() == "", timeout=10)
    # Stopped: the board empties and says so again; it never runs the logic itself.
    runner_stack.stop("idle")
    canvas.wait_until(lambda: not canvas.model.members and viewer.liveness == "not running", timeout=15)


def test_graph_menu_open_and_new_start_the_graph_then_view_it(runner_canvas, runner_stack) -> None:
    canvas = runner_canvas("first", pulse_graph(on="0"))
    other = runner_stack.write("second", pulse_graph(on="0"))
    canvas.load_graph(other)  # Graph > Open
    assert canvas.board.viewed_graph() == "second"
    assert "second" in runner_stack.client.smembers(rp.GRAPHS_KEY)
    assert set(canvas.model.members) == {"p1"}

    fresh = runner_stack.graphs / "third.json"
    canvas.board.new_graph(fresh)  # Graph > New
    canvas.wait_until(lambda: canvas.board.viewed_graph() == "third", timeout=40)
    canvas.wait_attached()
    assert fresh.is_file() and not canvas.model.members
    assert "third" in runner_stack.client.smembers(rp.GRAPHS_KEY)


def test_graph_menu_items_are_lifecycle_and_design_commands(runner_canvas, runner_stack) -> None:
    import dearpygui.dearpygui as dpg
    from samdesk_canvas.panels.file_explorer import DELETE_TAG, NEW_TAG, SAVE_TAG
    from samdesk_canvas.testing import invoke_callback

    canvas = runner_canvas("menu", pulse_graph(on="0"))
    client = runner_stack.client

    def press(tag: str) -> None:
        invoke_callback(dpg.get_item_callback(tag), tag, None, None)

    saves = stream_len(client, rp.design_stream("menu"))
    press(SAVE_TAG)
    canvas.settle()
    assert stream_len(client, rp.design_stream("menu")) == saves + 1

    press(NEW_TAG)  # lifecycle start with create, then view "untitled"
    canvas.wait_until(lambda: canvas.board.viewed_graph() == "untitled", timeout=40)
    canvas.wait_attached()
    assert (runner_stack.graphs / "untitled.json").is_file()
    assert client.smembers(rp.GRAPHS_KEY) >= {"menu", "untitled"}

    press(DELETE_TAG)  # lifecycle stop, delete the file, view the next graph file
    canvas.wait_until(lambda: canvas.board.viewed_graph() == "menu", timeout=40)
    assert not (runner_stack.graphs / "untitled.json").exists()
    assert "untitled" not in client.smembers(rp.GRAPHS_KEY)
    canvas.wait_attached()
    assert set(canvas.model.members) == {"p1"}


# --- nodes that write design: VisionBoard, IssueBuilder -------------------------------


def test_issue_builder_sends_the_typed_draft_before_file_issue(runner_canvas, runner_stack) -> None:
    document = {"members": {"ib": record("ib", "IssueBuilder")}, "connections": []}
    canvas = runner_canvas("issues", document)
    node = canvas.driver_for("IssueBuilder")
    node.set("chat", "the typed request")
    import issue_builder_app

    issue_builder_app.file_issue(node.tag_prefix)
    canvas.settle()
    snap = runner_stack.member("issues", "ib")
    assert snap.state["draft"] == "the typed request"
    # FILE_ISSUE reached the runner after the draft: with no repo cabled it
    # settles bad ("unplugged"), and the retry it keeps is that draft.
    assert wait_for(lambda: runner_stack.member("issues", "ib").state["lamp"] == "bad", 10)
    after = runner_stack.member("issues", "ib")
    assert after.state["note"] == "unplugged"
    assert after.state["pending"] == "the typed request"
    assert after.parameters["DRAFT"] == "the typed request"


def test_vision_board_commit_points_are_set_parameters(runner_canvas, runner_stack) -> None:
    from vision_board_frontend import app as vision_board_app

    document = {"members": {"vb": record("vb", "VisionBoard")}, "connections": []}
    canvas = runner_canvas("board", document)
    driver = canvas.driver_for("VisionBoard")
    board = driver.live_instance(vision_board_app._LIVE)
    design = rp.design_stream("board")
    sent = stream_len(runner_stack.client, design)

    note_id = board.place_note(150.0, 110.0)  # a sticky placed
    canvas.settle()
    notes = json.loads(runner_stack.state("board").document["members"]["vb"]["parameters"]["NOTES"])
    assert [n["id"] for n in notes] == [note_id]
    on_disk = json.loads(file_document(runner_stack, "board")["members"]["vb"]["parameters"]["NOTES"])
    assert [n["id"] for n in on_disk] == [note_id]

    board.press(150.0, 110.0)  # a drag released
    board.drag(40.0, 0.0)
    assert stream_len(runner_stack.client, design) == sent + 1, "a drag in progress sends nothing"
    board.release()
    canvas.settle()
    moved = json.loads(runner_stack.state("board").document["members"]["vb"]["parameters"]["NOTES"])
    assert moved[0]["x"] > notes[0]["x"]

    board.press(5.0, 5.0)  # a pan is the camera: view-local, nothing sent
    board.drag(30.0, 30.0)
    board.release()
    canvas.settle()
    assert stream_len(runner_stack.client, design) == sent + 2


def test_a_module_drop_is_add_member_and_connect(runner_canvas, runner_stack) -> None:
    from samdesk_canvas.board.modules import save_module

    module = {
        "members": {
            "a": record("a", "Pulse", 0, 0, parameters={"TIMER_ON": "0"}),
            "b": record("b", "Pulse", 300, 0, parameters={"TIMER_ON": "0"}),
        },
        "connections": [conn("a", "when", "b", "when", "when")],
    }
    canvas = runner_canvas("mods", {"members": {}, "connections": []})
    path = save_module("module-1", module)
    canvas.board.drop_module(path, (100.0, 100.0))
    canvas.settle()
    doc = runner_stack.state("mods").document
    assert len(doc["members"]) == 2 and not ({"a", "b"} & set(doc["members"]))
    assert len(doc["connections"]) == 1
    assert len(canvas.model.members) == 2
    assert len(canvas.board.cables.links) == 1


def test_when_events_flash_the_cable(runner_canvas, runner_stack) -> None:
    from samdesk_canvas.testing import NodeDriver
    from samdesk_ui.cables import pin_tag

    document = {
        "members": {
            "p1": record("p1", "Pulse", parameters={"TIMER_ON": "0"}),
            "p2": record("p2", "Pulse", 400, parameters={"TIMER_ON": "0"}),
        },
        "connections": [conn("p1", "when", "p2", "when", "when")],
    }
    canvas = runner_canvas("flash", document)
    assert len(canvas.board.cables.links) == 1
    tag = pin_tag("samdesk::p1", "when", "out")
    NodeDriver(canvas, "p1", "Pulse").click("pulse")
    flashes: list[float] = []
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not flashes:
        canvas.pump(1)
        value = float(canvas.board.cables.values.get(tag) or 0.0)
        if value > 0.0:
            flashes.append(value)
    assert flashes, "the when event never flashed the cable"


def test_every_catalog_node_is_a_view_of_the_runner(runner_canvas, runner_stack, caplog) -> None:
    """Each node's view builds from its member snapshot and draws with no view fault."""
    from samdesk_canvas.board.samdesk_registry import all_fe_specs, discover_samdesk_frontends

    discover_samdesk_frontends()
    names = sorted(spec.name for spec in all_fe_specs())
    assert "Pulse" in names and "IssueSelector" in names
    members = {
        f"n{i}": record(f"n{i}", name, 40 + 420 * (i % 4), 40 + 320 * (i // 4))
        for i, name in enumerate(names)
    }
    caplog.set_level("ERROR")
    canvas = runner_canvas("everything", {"members": members, "connections": []})
    canvas.pump(30)
    assert set(canvas.model.members) == set(members)
    assert "FeSpec.build failed" not in caplog.text, caplog.text
    faults = {}
    for member_id, rec in members.items():
        hooks = canvas.board.cables.hooks.get(f"samdesk::{member_id}")
        owner = getattr(getattr(hooks, "evaluate", None), "__self__", None)
        if owner is None:
            continue  # no model (VisionBoard): a plain view
        if getattr(owner, "view_fault", ""):
            faults[rec["node_name"]] = owner.view_fault
    assert not faults, faults
