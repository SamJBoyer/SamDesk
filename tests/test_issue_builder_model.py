"""Model of IssueBuilder (#503), and the VisionBoard decision (view only, no model).

Headless: the model runs on a ``samdesk_runtime.ModelHost`` with no Dear PyGui,
no canvas and no Redis, as a graph runner hosts it. The model writer
(``_define_issue``) and GitHub (``github_request``) are replaced with canned
answers, so nothing here calls a real model API or opens a real issue. The
canvas still hosts the same class through ``samdesk_ui.hosted_model``; its view
tests are the older ``test_issue_builder``.
"""

from __future__ import annotations

import base64
import os
import subprocess
import sys
import threading
import types
from pathlib import Path
from typing import Any, Mapping

import pytest

from samdesk_contracts.actions import PinSpec
from samdesk_contracts.runner.canvas_copy import CanvasCopy
from samdesk_contracts.runner.model import ModelContext, NodeModel, check_model_class
from samdesk_contracts.runner.protocol import E_BAD_REQUEST
from samdesk_runtime import ModelHost, RunnerError, Scheduler

import issue_builder_model as ibm
from issue_builder_model import IssueBuilderModel

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "source"
REPO = "https://github.com/acme/widgets"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 8
WAIT = 5.0

MODELS = {
    "IssueBuilder": IssueBuilderModel,
}


def conn(src: str, src_pin: str, dst: str, dst_pin: str, kind: str) -> dict[str, Any]:
    return {
        "src": {"member_id": src, "name": src_pin, "role": "out"},
        "dst": {"member_id": dst, "name": dst_pin, "role": "in"},
        "kind": kind,
    }


class Feed(NodeModel):
    """Stands in for a GhAccessNode: writes the repo the builder reads."""

    node_name = "Feed"
    pins = (PinSpec("repo", "repo", "out"),)

    def state(self) -> dict[str, Any]:
        return {}

    def restore(self, state: Mapping[str, Any]) -> None:
        pass


class Github:
    """Records each GitHub call and answers ``POST .../issues`` with a number."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Any]] = []

    def __call__(self, method: str, path: str, *, body: Any = None, **_extra: Any):
        self.calls.append((method, path, body))
        if method == "POST" and path.endswith("/issues"):
            return True, {"number": 40 + len(self.posts())}, ""
        return True, {"id": 9}, ""

    def posts(self) -> list[Any]:
        return [call for call in self.calls if call[0] == "POST"]


@pytest.fixture
def gh(monkeypatch: pytest.MonkeyPatch) -> Github:
    github = Github()
    monkeypatch.setenv("GH_TOKEN", "test-token")
    monkeypatch.setattr(ibm, "github_request", github)
    monkeypatch.setattr(ibm, "_define_issue", lambda request, model=ibm.DEFAULT_MODEL: ("A title", f"About: {request}"))
    return github


@pytest.fixture
def host():
    scheduler = Scheduler(name="issue-builder")
    yield ModelHost("builder", scheduler)
    scheduler.close()


def build(host: ModelHost, *, cabled: bool = True, **parameters: str) -> IssueBuilderModel:
    model = host.add_member("b", "IssueBuilder", IssueBuilderModel, parameters=parameters).model
    if cabled:
        feed = host.add_member("f", "Feed", Feed).model
        host.connect(conn("f", "repo", "b", "repo", "repo"))
        host.start()
        feed.emit_value("repo", REPO)
    else:
        host.start()
    return model  # type: ignore[return-value]


def state(host: ModelHost) -> dict[str, Any]:
    return host.snapshot("b")["state"]


def settled(host: ModelHost) -> bool:
    return host.scheduler.run_until(lambda: state(host)["lamp"] in ("good", "bad"), timeout=WAIT)


# --- the contract ---------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(MODELS))
def test_every_model_fits_the_contract(name: str) -> None:
    cls = MODELS[name]
    assert check_model_class(cls) == []
    assert cls.node_name == name
    assert issubclass(cls, CanvasCopy)


@pytest.mark.parametrize("name", sorted(MODELS))
def test_the_model_declares_the_same_pins_and_actions_as_the_view(name: str) -> None:
    from samdesk_contracts.discovery import node_module

    entry = node_module(name)
    spec = entry.get_model_spec()
    assert spec.name == name and spec.model is MODELS[name]
    actions = __import__(f"{entry.__name__.removesuffix('_node')}_actions")
    assert spec.model.pins == actions.PINS
    assert spec.model.actions == actions.ACTIONS


def _spec_load_leaks(names: list[str]) -> subprocess.CompletedProcess:
    code = (
        "import sys\n"
        "from samdesk_contracts.discovery import load_model_spec\n"
        "from samdesk_contracts.runner.model import check_model_class\n"
        f"for name in {names!r}:\n"
        "    spec = load_model_spec(name)\n"
        "    if name == 'VisionBoard':\n"
        "        assert spec is None, name\n"
        "        continue\n"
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
    return subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)


def test_loading_the_model_specs_imports_no_dear_pygui() -> None:
    """The runner imports each entry module for ``get_model_spec``; the view stays unloaded.

    VisionBoard has no model (view only, by decision), but a runner still imports
    its entry module to find that out, so that import must not load Dear PyGui either.
    """
    out = _spec_load_leaks(sorted(MODELS) + ["VisionBoard"])
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""


def test_the_runner_catalog_finds_the_model_and_reports_vision_board_no_model() -> None:
    from samdesk_runtime.runner.catalog import ModelCatalog

    catalog = ModelCatalog()
    for name, cls in MODELS.items():
        entry = catalog.lookup(name)
        assert entry.model is cls and not entry.failed and entry.problem == "", name
    board = catalog.lookup("VisionBoard")
    assert board.model is None and not board.failed and board.problem == ""


def test_vision_board_keeps_its_parameters_without_a_model() -> None:
    """The decision: no model; ``NOTES`` and ``CONTAINERS`` are graph strings a design command sets."""
    from vision_board_frontend.board import dump_board, load_board
    from vision_board_node import PARAMETERS

    assert PARAMETERS == ("NOTES", "CONTAINERS")
    board = load_board({})
    note = board.add_note(10.0, 20.0)
    board.add_container(0.0, 0.0, 200.0, 120.0)
    saved = dump_board(board)
    assert set(saved) == {"NOTES", "CONTAINERS"}
    again = dump_board(load_board(saved))
    assert again == saved
    assert load_board(saved).note(note.id) is not None


# --- the filing flow ------------------------------------------------------------


def test_a_press_files_the_draft_on_the_cabled_repo(gh: Github, host: ModelHost) -> None:
    build(host, DRAFT="fix the flicker", MODEL="grok-4.7")
    assert host.call("b", "FILE_ISSUE") is None
    assert state(host)["lamp"] == "working"
    assert settled(host)
    assert state(host)["lamp"] == "good" and state(host)["tip"] == "issue open"
    assert gh.posts() == [
        ("POST", "/repos/acme/widgets/issues", {"title": "A title", "body": "About: fix the flicker"})
    ]
    # An unchanged filed issue does not open a second one.
    host.call("b", "FILE_ISSUE")
    host.scheduler.run_until(lambda: False, timeout=0.2)
    assert len(gh.posts()) == 1
    assert host.snapshot("b")["state"]["draft"] == "fix the flicker"


def test_the_selected_model_writes_the_issue(monkeypatch: pytest.MonkeyPatch, gh: Github, host: ModelHost) -> None:
    seen: list[tuple[str, str]] = []

    def define(request: str, model: str = ibm.DEFAULT_MODEL) -> tuple[str, str]:
        seen.append((request, model))
        return "T", "B"

    monkeypatch.setattr(ibm, "_define_issue", define)
    build(host, DRAFT="fix it")
    host.call("b", "set_model", {"model": "claude-opus-5-5"})
    host.call("b", "FILE_ISSUE")
    assert settled(host)
    assert seen == [("fix it", "claude-opus-5-5")]
    assert host.snapshot("b")["parameters"]["MODEL"] == "claude-opus-5-5"
    host.call("b", "set_model", {"model": "nonsense"})
    assert state(host)["model"] == ibm.DEFAULT_MODEL


def test_define_issue_uses_the_sdk_fake_and_never_the_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """``_define_issue`` against a fake ``cursor_sdk``: tools are off, the reply is parsed."""
    calls: list[Any] = []

    class Options:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

    class Agent:
        @staticmethod
        def prompt(text: str, options: Options) -> Any:
            calls.append((text, options.kwargs))
            return types.SimpleNamespace(status="finished", result="TITLE: Flicker\nBODY:\nIt jumps.")

    fake = types.ModuleType("cursor_sdk")
    fake.Agent, fake.AgentOptions, fake.LocalAgentOptions = Agent, Options, Options  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "cursor_sdk", fake)
    assert ibm._define_issue("fix the flicker", "grok-4.7") == ("Flicker", "It jumps.")
    assert calls[0][1]["tools"] == [] and calls[0][1]["model"] == "grok-4.7"


def test_an_unplugged_repo_fails_the_lamp_and_files_nothing(gh: Github, host: ModelHost) -> None:
    build(host, cabled=False, DRAFT="fix the flicker")
    host.call("b", "FILE_ISSUE")
    s = state(host)
    assert s["lamp"] == "bad" and s["note"] == "unplugged" and s["tip"] == "unplugged"
    assert s["pending"] == "fix the flicker"
    assert gh.calls == []
    params = host.snapshot("b")["parameters"]
    assert params["PENDING"] == "fix the flicker" and params["SETTLED"] == "1"


def test_a_missing_token_fails_before_the_model_runs(monkeypatch: pytest.MonkeyPatch, gh: Github, host: ModelHost) -> None:
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(ibm, "resolve_github_token", lambda: "")
    monkeypatch.setattr(ibm, "_define_issue", lambda *_a, **_k: pytest.fail("model"))
    build(host, DRAFT="fix the flicker")
    host.call("b", "FILE_ISSUE")
    assert state(host)["lamp"] == "bad" and "GH_TOKEN" in state(host)["note"]


def test_an_unchanged_failure_retries_the_same_request(monkeypatch: pytest.MonkeyPatch, gh: Github, host: ModelHost) -> None:
    fail = {"on": True}
    asked: list[str] = []

    def define(request: str, model: str = ibm.DEFAULT_MODEL) -> tuple[str, str]:
        asked.append(request)
        if fail["on"]:
            raise RuntimeError("model")
        return "T", "B"

    monkeypatch.setattr(ibm, "_define_issue", define)
    build(host, DRAFT="fix the flicker")
    host.call("b", "FILE_ISSUE")
    assert settled(host)
    assert state(host)["lamp"] == "bad" and state(host)["note"] == "model"
    assert gh.posts() == []
    fail["on"] = False
    host.call("b", "FILE_ISSUE")
    assert host.scheduler.run_until(lambda: state(host)["lamp"] == "good", timeout=WAIT)
    assert asked == ["fix the flicker", "fix the flicker"] and len(gh.posts()) == 1
    assert state(host)["pending"] == ""


def test_a_worker_crash_is_a_model_failure(monkeypatch: pytest.MonkeyPatch, gh: Github, host: ModelHost) -> None:
    def define(*_a: Any, **_k: Any) -> tuple[str, str]:
        raise ValueError("boom")

    monkeypatch.setattr(ibm, "_define_issue", define)
    build(host, DRAFT="x")
    host.call("b", "FILE_ISSUE")
    assert settled(host)
    assert state(host)["note"] == "model" and gh.posts() == []


def test_editing_the_text_after_a_result_is_a_new_draft(gh: Github, host: ModelHost) -> None:
    build(host, DRAFT="fix the flicker")
    host.call("b", "FILE_ISSUE")
    assert settled(host) and state(host)["lamp"] == "good"
    host.call("b", "set_draft", {"text": "fix the button"})
    assert state(host)["lamp"] == "idle"
    assert host.snapshot("b")["parameters"]["PENDING"] == ""
    host.call("b", "FILE_ISSUE")
    assert host.scheduler.run_until(lambda: len(gh.posts()) == 2, timeout=WAIT)


def test_a_reflow_keeps_a_settled_text_settled(gh: Github, host: ModelHost) -> None:
    build(host, cabled=False, DRAFT="one two three")
    host.call("b", "FILE_ISSUE")
    assert state(host)["lamp"] == "bad"
    host.call("b", "set_draft", {"text": "one two\nthree", "rewrap": True})
    s = state(host)
    assert s["lamp"] == "bad" and s["shown"] == "one two\nthree" and s["pending"] == "one two\nthree"
    assert host.snapshot("b")["parameters"]["SETTLED"] == "1"


def test_capture_keeps_the_retry_and_a_new_model_reads_it_back(gh: Github, host: ModelHost) -> None:
    build(host, cabled=False, DRAFT="fix the flicker")
    host.call("b", "FILE_ISSUE")
    saved = host.snapshot("b")["parameters"]
    assert set(saved) == {"DRAFT", "PENDING", "SETTLED", "MODEL"}
    reopened = ModelHost("again", host.scheduler)
    model = reopened.add_member("b", "IssueBuilder", IssueBuilderModel, parameters=saved).model
    assert ibm._next_request(model._draft, model._shown, model._pending) == "fix the flicker"  # type: ignore[attr-defined]
    done = ModelHost("done", host.scheduler)
    ok = done.add_member("b", "IssueBuilder", IssueBuilderModel, parameters={"DRAFT": "x", "SETTLED": "1"}).model
    assert ibm._next_request(ok._draft, ok._shown, ok._pending) == ""  # type: ignore[attr-defined]


def test_a_design_command_can_set_the_draft(gh: Github, host: ModelHost) -> None:
    build(host)
    host.set_parameters("b", {"DRAFT": "from a design command", "MODEL": "grok-4.7"})
    s = state(host)
    assert s["draft"] == "from a design command" and s["model"] == "grok-4.7"
    host.call("b", "FILE_ISSUE")
    assert settled(host) and gh.posts()[0][2]["body"] == "About: from a design command"


def test_a_filing_in_flight_when_the_runner_died_comes_back_interrupted(host: ModelHost) -> None:
    model = IssueBuilderModel(ModelContext(graph="g", member_id="b", port=None, parameters={"DRAFT": "fix it"}))  # type: ignore[arg-type]
    model.restore({"lamp": "working", "pending": "fix it", "shown": "fix it", "note": ""})
    s = model.state()
    assert s["lamp"] == "bad" and s["note"] == "interrupted" and s["pending"] == "fix it"
    # An older or empty snapshot is accepted, and one for another draft keeps no retry.
    other = IssueBuilderModel(ModelContext(graph="g", member_id="b", port=None, parameters={"DRAFT": "new"}))  # type: ignore[arg-type]
    other.restore({"lamp": "bad", "pending": "old", "shown": "old"})
    other.restore({})
    assert other.state()["lamp"] == "idle" and other.state()["pending"] == ""


# --- photos ---------------------------------------------------------------------


def test_a_pasted_photo_is_uploaded_onto_the_issue(monkeypatch: pytest.MonkeyPatch, gh: Github, host: ModelHost) -> None:
    uploaded: list[tuple[int, bytes, str, str]] = []

    def upload(repo_id: int, data: bytes, mime: str, name: str) -> str:
        uploaded.append((repo_id, data, mime, name))
        return "https://github.com/user-attachments/assets/abc"

    monkeypatch.setattr(ibm, "_upload_attachment", upload)
    build(host, DRAFT="fix the flicker")
    assert host.call("b", "add_photo", {"data": base64.b64encode(PNG).decode(), "mime": "image/png"}) is True
    assert state(host)["photos"] == 1
    host.call("b", "FILE_ISSUE")
    assert settled(host) and state(host)["lamp"] == "good"
    assert uploaded == [(9, PNG, "image/png", "photo-1.png")]
    assert gh.posts()[0][2]["body"].endswith("![photo](https://github.com/user-attachments/assets/abc)")
    assert state(host)["photos"] == 0


def test_a_photo_alone_files_with_a_placeholder_request(monkeypatch: pytest.MonkeyPatch, gh: Github, host: ModelHost) -> None:
    monkeypatch.setattr(ibm, "_upload_attachment", lambda *_a, **_k: "https://example.test/a.png")
    build(host)
    host.call("b", "add_photo", {"data": base64.b64encode(PNG).decode()})
    host.call("b", "FILE_ISSUE")
    assert settled(host) and state(host)["lamp"] == "good"
    assert "see the attached photo" in gh.posts()[0][2]["body"]


def test_photos_that_are_not_images_or_too_many_are_refused(host: ModelHost) -> None:
    build(host)
    assert host.call("b", "add_photo", {"data": "!!not base64!!"}) is False
    assert host.call("b", "add_photo", {"data": base64.b64encode(b"plain text").decode()}) is False
    for _ in range(ibm._MAX_PHOTOS):
        assert host.call("b", "add_photo", {"data": base64.b64encode(PNG).decode()}) is True
    assert host.call("b", "add_photo", {"data": base64.b64encode(PNG).decode()}) is False
    with pytest.raises(RunnerError) as caught:
        host.call("b", "add_photo", {})
    assert caught.value.code == E_BAD_REQUEST


# --- stop -----------------------------------------------------------------------


def test_nothing_is_opened_after_the_member_stops(monkeypatch: pytest.MonkeyPatch, gh: Github, host: ModelHost) -> None:
    inside, release = threading.Event(), threading.Event()

    def define(request: str, model: str = ibm.DEFAULT_MODEL) -> tuple[str, str]:
        inside.set()
        release.wait(timeout=WAIT)
        return "T", "B"

    monkeypatch.setattr(ibm, "_define_issue", define)
    build(host, DRAFT="fix it")
    host.call("b", "FILE_ISSUE")
    assert inside.wait(WAIT)
    host.stop()
    release.set()
    host.scheduler.run_until(lambda: False, timeout=0.3)
    assert gh.posts() == []


# --- the passive copy -----------------------------------------------------------


def test_a_passive_canvas_copy_files_nothing_until_the_runner_lets_go(gh: Github, host: ModelHost) -> None:
    model = build(host, DRAFT="fix the flicker")
    reason = IssueBuilderModel.passive_reason("site")
    owned = {"yes": True}
    model.passive_probe = lambda: reason if owned["yes"] else ""
    host.call("b", "FILE_ISSUE")
    host.scheduler.run_until(lambda: False, timeout=0.2)
    s = state(host)
    assert gh.calls == [] and s["lamp"] == "idle" and s["passive"] == reason and s["tip"] == reason
    assert s["pending"] == ""  # nothing was settled
    # Typing and the dropdown still work on the passive copy.
    host.call("b", "set_draft", {"text": "fix the button"})
    assert state(host)["draft"] == "fix the button"
    # The graph leaves the running set: the copy acts again.
    owned["yes"] = False
    model.set_passive("")
    host.call("b", "FILE_ISSUE")
    assert settled(host) and len(gh.posts()) == 1


def test_a_runner_copy_is_never_passive(gh: Github, host: ModelHost) -> None:
    model = build(host, DRAFT="fix it")
    assert model.passive_probe is None and model.acting_passive() is False
    host.call("b", "FILE_ISSUE")
    assert settled(host) and len(gh.posts()) == 1
