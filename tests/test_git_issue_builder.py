"""Git Issue Builder: define a chat request and open it as a GitHub issue."""

from __future__ import annotations

import pytest
from megadesk_contracts.cables import pin_tag

import git_issue_builder_app as app

GIT_URL = "https://github.com/acme/widgets"


def test_parse_issue_reads_title_and_body() -> None:
    title, body = app._parse_issue(
        "TITLE: Login flicker\nBODY:\nThe first frame paints early.\n",
        "fix the flicker",
    )
    assert title == "Login flicker"
    assert body == "The first frame paints early."


def test_parse_issue_strips_a_fence_and_falls_back() -> None:
    title, body = app._parse_issue(
        "```\nstyles land late\nthe button jumps\n```",
        "rough",
    )
    assert title == "styles land late"
    assert body == "the button jumps"


def test_parse_issue_finds_a_title_after_a_preamble() -> None:
    title, body = app._parse_issue(
        "Sure — here is the issue:\n\nTITLE: Login flicker\nBODY:\nThe first frame paints early.",
        "rough",
    )
    assert title == "Login flicker"
    assert body == "The first frame paints early."


def test_parse_issue_reads_bold_labels_and_a_bare_title() -> None:
    title, body = app._parse_issue(
        "**TITLE:** Login flicker\n**BODY:**\nThe first frame paints early.",
        "rough",
    )
    assert title == "Login flicker"
    assert body == "The first frame paints early."

    title, body = app._parse_issue(
        "TITLE: Login flicker\nThe first frame paints early.",
        "rough",
    )
    assert title == "Login flicker"
    assert body == "The first frame paints early."


def test_parse_issue_keeps_a_code_sample_in_the_body() -> None:
    title, body = app._parse_issue(
        "TITLE: Login flicker\nBODY:\nSee\n```\nnot a title\n```\n",
        "rough",
    )
    assert title == "Login flicker"
    assert "```\nnot a title\n```" in body


def test_wrap_keeps_each_line_inside_the_field() -> None:
    text = app._wrap(
        "the login form flickers on the first paint because styles land "
        "after the frame and the button jumps"
    )
    assert "\n" in text
    budget = app._line_budget()
    for line in text.splitlines():
        assert line == "" or not app._too_wide(line, budget, None)


def test_parse_issue_reads_a_fenced_issue_after_a_preamble() -> None:
    title, body = app._parse_issue(
        "Here you go:\n```\nTITLE: Login flicker\nBODY:\nThe first frame paints early.\n```",
        "rough",
    )
    assert title == "Login flicker"
    assert body == "The first frame paints early."


def test_next_request_retries_an_unchanged_failure() -> None:
    shown = app._error_text("fix the flicker", "unplugged")
    assert app._next_request(shown, shown, "fix the flicker") == "fix the flicker"
    assert app._next_request(shown + "\nalso the button", shown, "fix the flicker") == (
        "also the button"
    )
    assert app._next_request(shown, shown, "") == ""


def test_file_request_opens_the_defined_issue(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "test-token")
    calls: list[tuple] = []

    def define(request: str) -> tuple[str, str]:
        assert request == "fix the flicker"
        return "Login flicker", "The first frame paints early."

    def github(method: str, path: str, *, body=None, **_extra):
        calls.append((method, path, body))
        return True, {"number": 12, "title": body["title"]}, ""

    monkeypatch.setattr(app, "_define_issue", define)
    monkeypatch.setattr(app, "github_request", github)

    filed = app._file_request("fix the flicker", GIT_URL)

    assert filed.number == 12
    assert filed.title == "Login flicker"
    assert calls == [
        (
            "POST",
            "/repos/acme/widgets/issues",
            {"title": "Login flicker", "body": "The first frame paints early."},
        )
    ]


def test_file_request_skips_github_when_the_model_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GH_TOKEN", "test-token")

    def define(_request: str) -> tuple[str, str]:
        raise RuntimeError("model")

    def github(*_args, **_kwargs):
        raise AssertionError("github")

    monkeypatch.setattr(app, "_define_issue", define)
    monkeypatch.setattr(app, "github_request", github)

    with pytest.raises(RuntimeError, match="model"):
        app._file_request("fix the flicker", GIT_URL)


def test_file_request_refuses_an_empty_cable() -> None:
    with pytest.raises(RuntimeError, match="unplugged"):
        app._file_request("fix the flicker", "")


def test_file_request_skips_the_model_without_a_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    def define(_request: str) -> tuple[str, str]:
        raise AssertionError("model")

    monkeypatch.setattr(app, "_define_issue", define)

    with pytest.raises(RuntimeError, match="GH_TOKEN"):
        app._file_request("fix the flicker", GIT_URL)


def test_file_request_does_not_open_after_the_node_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GH_TOKEN", "test-token")
    calls: list[str] = []
    state = {"closed": False}

    def define(_request: str) -> tuple[str, str]:
        state["closed"] = True
        return "Login flicker", "The first frame paints early."

    def github(*_args, **_kwargs):
        calls.append("github")
        return True, {"number": 12}, ""

    monkeypatch.setattr(app, "_define_issue", define)
    monkeypatch.setattr(app, "github_request", github)

    with pytest.raises(app._Closed):
        app._file_request("fix the flicker", GIT_URL, closed=lambda: state["closed"])
    assert calls == []


def test_a_plain_draft_is_the_request() -> None:
    node = app.IssueBuilder({"DRAFT": "fix the flicker"})
    assert node._shown == ""
    assert app._next_request(node._draft, node._shown, node._pending) == "fix the flicker"


def test_a_settled_failure_retries_and_a_settled_issue_does_not() -> None:
    failed = app._error_text("fix the flicker", "unplugged")
    node = app.IssueBuilder(
        {"DRAFT": failed, "PENDING": "fix the flicker", "SETTLED": "1"}
    )
    assert app._next_request(failed, node._shown, node._pending) == "fix the flicker"

    filed = app.Filed("Login flicker", "The first frame paints early.", 12, "fix the flicker")
    shown = app._filed_text(filed)
    done = app.IssueBuilder({"DRAFT": shown, "SETTLED": "1"})
    assert app._next_request(shown, done._shown, done._pending) == ""


@pytest.mark.canvas
def test_enter_defines_and_files_on_the_git_sink(monkeypatch, harness) -> None:
    git = harness.drop("git")
    node = harness.drop("git_issue_builder")
    git.type_into("git_url", GIT_URL)
    harness.engine.on_link(
        "graph_editor",
        (
            pin_tag(git.tag_prefix, "git", "out"),
            pin_tag(node.tag_prefix, "git", "in"),
        ),
    )
    harness.pump(3)

    def define(request: str) -> tuple[str, str]:
        assert request == "fix the flicker"
        return "Login flicker", "The first frame paints early."

    def github(method: str, path: str, *, body=None, **_extra):
        assert method == "POST"
        assert path == "/repos/acme/widgets/issues"
        assert body["title"] == "Login flicker"
        return True, {"number": 12}, ""

    monkeypatch.setenv("GH_TOKEN", "test-token")
    monkeypatch.setattr(app, "_define_issue", define)
    monkeypatch.setattr(app, "github_request", github)

    node.set("chat", "fix the flicker")
    node.fire("chat")
    harness.wait_until(
        lambda: "#12" in str(node.get("chat")),
        message="filed issue to show in the chat",
    )
    text = str(node.get("chat"))
    assert "Login flicker" in text
    assert "The first frame paints early." in text
    saved = app.read_parameters(node.tag_prefix)
    restored = app.IssueBuilder(saved)
    assert app._next_request(saved["DRAFT"], restored._shown, restored._pending) == ""


@pytest.mark.canvas
def test_enter_without_a_cable_stays_on_the_node(harness) -> None:
    node = harness.drop("git_issue_builder")
    node.set("chat", "fix the flicker")
    node.fire("chat")
    assert "unplugged" in str(node.get("chat"))
    assert "fix the flicker" in str(node.get("chat"))
    saved = app.read_parameters(node.tag_prefix)
    assert saved["PENDING"] == "fix the flicker"
    assert saved["SETTLED"] == "1"
    restored = app.IssueBuilder(saved)
    assert (
        app._next_request(saved["DRAFT"], restored._shown, restored._pending)
        == "fix the flicker"
    )
