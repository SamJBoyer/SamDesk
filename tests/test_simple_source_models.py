"""Models of the simple sources (#498): Pulse, Model, Folder, FreehandCommand, PRNumber, Webhook.

Headless: each model runs on a ``samdesk_runtime.ModelHost`` with no Dear
PyGui, no canvas and no Redis, as a graph runner hosts it. The canvas still
hosts the same classes through ``samdesk_ui.hosted_model`` (its view tests are
the older ``test_pulse_node``, ``test_model_queue``, ``test_folder_cable``,
``test_freehand_command`` and ``test_pr_number``).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping

import pytest

from samdesk_contracts.actions import PinSpec
from samdesk_contracts.json_cable import delivery_log, store_pull_request
from samdesk_contracts.runner.model import ModelContext, NodeModel, check_model_class
from samdesk_contracts.runner.protocol import E_BAD_REQUEST, E_FAILED, MEMBER_OK
from samdesk_runtime import ModelHost, RunnerError, Scheduler

from folder_model import FolderModel
from freehand_command_model import FreehandCommandModel
from model_model import ModelModel
from pr_number_model import PRNumberModel, pull_number
from pulse_model import PulseModel
from webhook_model import WebhookModel

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "source"

MODELS = {
    "Pulse": PulseModel,
    "Model": ModelModel,
    "Folder": FolderModel,
    "FreehandCommand": FreehandCommandModel,
    "PRNumber": PRNumberModel,
    "Webhook": WebhookModel,
}


def conn(src: str, src_pin: str, dst: str, dst_pin: str, kind: str) -> dict[str, Any]:
    return {
        "src": {"member_id": src, "name": src_pin, "role": "out"},
        "dst": {"member_id": dst, "name": dst_pin, "role": "in"},
        "kind": kind,
    }


class Sink(NodeModel):
    """Records what reaches its inputs."""

    node_name = "Sink"
    pins = (
        PinSpec("when", "when", "in"),
        PinSpec("model", "model", "in"),
        PinSpec("folder", "folder", "in"),
        PinSpec("command", "command", "in"),
        PinSpec("json", "json", "in"),
    )

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        self.whens = 0
        self.values: list[tuple[str, Any]] = []

    def state(self) -> dict[str, Any]:
        return {}

    def restore(self, state: Mapping[str, Any]) -> None:
        pass

    def on_when(self, pin: str) -> None:
        self.whens += 1

    def on_value(self, pin: str, value: Any) -> None:
        self.values.append((pin, value))


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def host(clock: Clock):
    """A host on a scheduler whose clock the test moves (timers only; no workers)."""
    scheduler = Scheduler(clock=clock, name="test")
    yield ModelHost("simple", scheduler)
    scheduler.close()


@pytest.fixture
def live_host():
    """A host on a real-clock scheduler, for models that use workers."""
    scheduler = Scheduler(name="test")
    yield ModelHost("simple", scheduler), scheduler
    scheduler.close()


def advance(host: ModelHost, clock: Clock, seconds: float, step: float = 0.01) -> None:
    end = clock.now + seconds
    while clock.now < end - 1e-9:
        clock.now = min(end, clock.now + step)
        host.scheduler.run_once()


# --- the contract --------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(MODELS))
def test_every_model_fits_the_contract(name: str) -> None:
    cls = MODELS[name]
    assert check_model_class(cls) == []
    assert cls.node_name == name


@pytest.mark.parametrize("name", sorted(MODELS))
def test_the_model_declares_the_same_pins_and_actions_as_the_view(name: str) -> None:
    from samdesk_contracts.discovery import node_module

    entry = node_module(name)
    spec = entry.get_model_spec()
    assert spec.name == name and spec.model is MODELS[name]
    actions = __import__(f"{entry.__name__.removesuffix('_node')}_actions")
    assert spec.model.pins == actions.PINS
    assert spec.model.actions == actions.ACTIONS


def test_loading_the_model_specs_imports_no_dear_pygui() -> None:
    """The runner imports each entry module for ``get_model_spec``; the view stays unloaded."""
    names = sorted(MODELS)
    code = (
        "import sys\n"
        "from samdesk_contracts.discovery import load_model_spec\n"
        "from samdesk_contracts.runner.model import check_model_class\n"
        f"for name in {names!r}:\n"
        "    spec = load_model_spec(name)\n"
        "    assert spec is not None and spec.name == name, name\n"
        "    assert check_model_class(spec.model) == [], name\n"
        "leaked = sorted(m for m in sys.modules if m.split('.')[0] in "
        "{'dearpygui', 'samdesk_ui', 'samdesk_canvas', 'samdesk_engine'} or m.endswith('_app'))\n"
        "print(','.join(leaked))\n"
    )
    env = {
        "PYTHONPATH": str(SOURCE / "contracts"),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "SAMDESK_LOGS_ROOT": os.environ.get("SAMDESK_LOGS_ROOT", ""),
    }
    out = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""


def test_the_runner_catalog_finds_the_six_models() -> None:
    from samdesk_runtime.runner.catalog import ModelCatalog

    catalog = ModelCatalog()
    for name, cls in MODELS.items():
        entry = catalog.lookup(name)
        assert entry.model is cls and not entry.failed and entry.problem == "", name


# --- Pulse ----------------------------------------------------------------------


def test_pulse_fires_by_hand_and_from_an_incoming_when(host: ModelHost) -> None:
    host.add_member("p", "Pulse", PulseModel)
    host.add_member("q", "Pulse", PulseModel)
    sink = host.add_member("s", "Sink", Sink).model
    host.connect(conn("p", "when", "q", "when", "when"))
    host.connect(conn("q", "when", "s", "when", "when"))
    host.start()
    assert host.call("p", "PULSE") is None
    assert sink.whens == 1
    assert host.snapshot("p")["state"]["pulses"] == 1
    assert host.snapshot("q")["state"]["pulses"] == 1


def test_pulse_timer_is_a_scheduler_timer(host: ModelHost, clock: Clock) -> None:
    host.add_member("p", "Pulse", PulseModel, parameters={"TIMER_ON": "1", "TIMER_SEC": "0.1"})
    sink = host.add_member("s", "Sink", Sink).model
    host.connect(conn("p", "when", "s", "when", "when"))
    advance(host, clock, 0.5)
    assert sink.whens == 0  # not started: no timer
    host.start()
    advance(host, clock, 0.35)
    assert sink.whens == 3
    host.call("p", "set_timer", {"on": False, "seconds": 0.1})
    advance(host, clock, 0.5)
    assert sink.whens == 3
    assert host.snapshot("p")["parameters"] == {"TIMER_SEC": "0.1", "TIMER_ON": "0"}
    host.call("p", "set_timer", {"on": True, "seconds": 0.2})
    advance(host, clock, 0.45)
    assert sink.whens == 5
    host.stop()
    advance(host, clock, 1.0)
    assert sink.whens == 5


def test_pulse_parameters_are_normalized_and_clamped(host: ModelHost) -> None:
    model = host.add_member(
        "p", "Pulse", PulseModel, parameters={"TIMER_ON": "True", "TIMER_SEC": "30"}
    ).model
    assert model.parameters() == {"TIMER_SEC": "30.0", "TIMER_ON": "1"}
    host.start()
    host.call("p", "set_timer", {"on": True, "seconds": 0.001})
    assert model.state()["seconds"] == 0.05
    host.set_parameters("p", {"TIMER_SEC": "300"})
    assert model.state()["seconds"] == 300.0
    host.set_parameters("p", {"TIMER_SEC": "5000"})
    assert model.state() == {"timer_on": True, "seconds": 3600.0, "pulses": 0}
    # The clamped value is what the model publishes and the graph file keeps.
    assert model.parameters()["TIMER_SEC"] == "3600.0"
    assert host.snapshot("p")["parameters"]["TIMER_SEC"] == "3600.0"
    with pytest.raises(RunnerError) as caught:
        host.call("p", "set_timer", {"on": "yes", "seconds": 1})
    assert caught.value.code == E_BAD_REQUEST


def test_pulse_state_survives_a_reload(host: ModelHost) -> None:
    host.add_member("p", "Pulse", PulseModel)
    host.start()
    host.call("p", "PULSE")
    host.call("p", "PULSE")
    member, cut = host.reload_member("p", PulseModel)
    assert cut == [] and member.status == MEMBER_OK
    assert member.model.state()["pulses"] == 2
    member.model.restore({"pulses": "junk"})
    assert member.model.state()["pulses"] == 0


# --- Model ----------------------------------------------------------------------


def test_model_queues_trims_and_broadcasts(host: ModelHost, monkeypatch) -> None:
    import model_model

    monkeypatch.setattr(model_model, "load_catalog", lambda: [])
    monkeypatch.setattr(model_model, "list_anthropic_models", model_model.static_anthropic_catalog)
    host.add_member(
        "m", "Model", ModelModel, parameters={"MAX_DEPTH": "2", "SHORT_LIST": "a|b|c", "CHOSEN": "a"}
    )
    sink = host.add_member("s", "Sink", Sink).model
    host.connect(conn("m", "model", "s", "model", "model"))
    host.start()
    assert host.call("m", "SHORT_LIST") == ["b", "c"]
    assert host.snapshot("m")["outputs"] == {"model": "c"}
    assert sink.values[-1] == ("model", "c")
    assert host.call("m", "SELECT_MODEL", {"model": ""}) is False
    assert host.call("m", "USE_MODEL", {"model": "missing"}) is False
    assert host.call("m", "SELECT_MODEL", {"model": "d"}) is True
    assert host.call("m", "SHORT_LIST") == ["c", "d"]
    assert host.call("m", "USE_MODEL", {"model": "d"}) is True
    assert sink.values[-1] == ("model", "d")
    host.call("m", "set_depth", {"depth": 1})
    assert host.snapshot("m")["state"]["short_list"] == ["d"]
    assert host.snapshot("m")["parameters"] == {
        "MAX_DEPTH": "1",
        "SHORT_LIST": "d",
        "CHOSEN": "d",
        "PROVIDER": "cursor",
    }
    host.call("m", "set_depth", {"depth": 99})
    assert host.snapshot("m")["state"]["depth"] == 20


def test_model_loads_its_catalog_on_a_worker(live_host, monkeypatch) -> None:
    import model_model

    host, scheduler = live_host
    monkeypatch.setattr(model_model, "load_catalog", lambda: ["grok-4.7", "composer-2.5 fast=true"])
    monkeypatch.setattr(model_model, "list_anthropic_models", model_model.static_anthropic_catalog)
    host.add_member("m", "Model", ModelModel)
    host.start()
    assert scheduler.run_until(lambda: host.snapshot("m")["state"]["catalog"], timeout=5.0)
    assert host.call("m", "LIST_MODELS") == ["grok-4.7", "composer-2.5 fast=true"]
    member, _ = host.reload_member("m", ModelModel)
    assert member.model.list_models() == ["grok-4.7", "composer-2.5 fast=true"]


# --- Folder ---------------------------------------------------------------------


def test_folder_broadcasts_a_grant_name_never_a_path(host: ModelHost, monkeypatch, tmp_path) -> None:
    monkeypatch.setenv(
        "SAMDESK_FOLDERS",
        json.dumps({"notes": {"path": str(tmp_path), "writable": True}, "inbox": str(tmp_path)}),
    )
    host.add_member("f", "Folder", FolderModel, parameters={"FOLDER": "notes"})
    sink = host.add_member("s", "Sink", Sink).model
    host.connect(conn("f", "folder", "s", "folder", "folder"))
    host.start()
    assert sink.values == [("folder", "notes")]
    assert host.call("f", "LIST_FOLDERS") == [
        {"name": "inbox", "writable": False},
        {"name": "notes", "writable": True},
    ]
    assert host.snapshot("f")["state"]["lamp"] == "granted"
    host.call("f", "SET_FOLDER", {"name": "research"})
    snap = host.snapshot("f")
    assert snap["state"]["lamp"] == "missing" and snap["state"]["items"][-1] == "research"
    assert snap["parameters"] == {"FOLDER": "research"}
    host.call("f", "SET_FOLDER", {"name": ""})
    assert host.snapshot("f")["state"]["lamp"] == "none"
    with pytest.raises(RunnerError) as caught:
        host.call("f", "SET_FOLDER", {"name": "../etc"})
    assert caught.value.code == E_FAILED and "not a folder name" in caught.value.detail
    assert str(tmp_path) not in json.dumps(host.snapshot("f"))


# --- FreehandCommand ---------------------------------------------------------


def test_freehand_command_commits_onto_command(host: ModelHost) -> None:
    host.add_member("c", "FreehandCommand", FreehandCommandModel, parameters={"PROMPT": "saved"})
    sink = host.add_member("s", "Sink", Sink).model
    host.connect(conn("c", "command", "s", "command", "command"))
    host.start()
    assert sink.values == [("command", "saved")]
    assert host.call("c", "INSERT_PROMPT", {"prompt": "fix the gate"}) is True
    assert sink.values[-1] == ("command", "fix the gate")
    snap = host.snapshot("c")
    assert snap["state"] == {"committed": "fix the gate", "commits": 1}
    assert snap["parameters"] == {"PROMPT": "fix the gate"}
    host.set_parameters("c", {"PROMPT": "from the design"})
    assert sink.values[-1] == ("command", "from the design")


# --- Webhook and PRNumber -------------------------------------------------------


def _pull(number: int, action: str = "opened") -> dict[str, Any]:
    return {"action": action, "number": number, "pull_request": {"number": number, "title": f"pr {number}"}}


def test_pr_number_reads_each_new_packet(host: ModelHost) -> None:
    model = host.add_member("n", "PRNumber", PRNumberModel).model
    host.start()
    model.on_value("json", {"event": "pull_request", "delivery": "d1", "body": _pull(7)})
    assert model.state() == {"number": "7", "delivery": "d1", "arrivals": 1}
    model.on_value("json", {"event": "push", "delivery": "d2", "body": {"number": 9}})
    model.on_value("json", {"event": "pull_request", "delivery": "", "body": {"number": 9}})
    model.on_value("json", None)  # a cut cable leaves the number up
    assert model.state()["number"] == "7"
    model.on_value("json", {"event": "pull_request", "delivery": "d1", "body": {"action": "edited"}})
    assert model.state() == {"number": "", "delivery": "d1", "arrivals": 1}
    assert pull_number({"body": {"pull_request": {"number": 12}}}) == "12"


def test_webhook_watches_the_delivery_log_and_feeds_pr_number(live_host) -> None:
    host, scheduler = live_host
    log = delivery_log()
    store_pull_request("pull_request", "old", _pull(1), log)
    webhook = host.add_member("w", "Webhook", WebhookModel).model
    number = host.add_member("n", "PRNumber", PRNumberModel).model
    host.connect(conn("w", "json", "n", "json", "json"))
    host.start()
    assert scheduler.run_until(lambda: webhook.state()["primed"], timeout=5.0)
    state = webhook.state()
    assert state["lit"] and state["action"] == "opened" and state["line"] == "1 pr 1"
    assert number.state()["number"] == ""  # opening onto the log replays nothing

    store_pull_request("pull_request", "new", _pull(356, "closed"), log)
    assert scheduler.run_until(lambda: number.state()["number"] == "356", timeout=5.0)
    assert webhook.state()["action"] == "closed"
    assert host.snapshot("w")["outputs"]["json"]["delivery"] == "new"

    # A reload keeps the read offset, so a delivery that lands meanwhile is not lost.
    host.stop()
    store_pull_request("pull_request", "while-down", _pull(357), log)
    member, _ = host.reload_member("w", WebhookModel)
    assert member.model.state()["primed"] and member.model.state()["offset"] > state["offset"]
    host.start()
    assert scheduler.run_until(lambda: number.state()["number"] == "357", timeout=5.0)
