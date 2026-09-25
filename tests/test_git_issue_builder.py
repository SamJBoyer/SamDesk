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


def test_next_request_retries_an_unchanged_failure() -> None:
    shown = app._error_text("fix the flicker", "unplugged")
    assert app._next_request(shown, shown, "fix the flicker") == "fix the flicker"
    assert app._next_request(shown + "\nalso the button", shown, "fix the flicker") == (
        "also the button"
    )
    assert app._next_request(shown, shown, "") == ""


def test_file_request_opens_the_defined_issue(monkeypatch: pytest.MonkeyPatch) -> None:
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


@pytest.mark.canvas
def test_enter_without_a_cable_stays_on_the_node(harness) -> None:
    node = harness.drop("git_issue_builder")
    node.set("chat", "fix the flicker")
    node.fire("chat")
    assert "unplugged" in str(node.get("chat"))
    assert "fix the flicker" in str(node.get("chat"))
