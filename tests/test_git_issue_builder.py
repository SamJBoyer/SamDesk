"""Git Issue Builder: define a chat request and open it as a GitHub issue."""

from __future__ import annotations

import pytest
from megadesk_contracts.cables import pin_tag
from megadesk_contracts.chrome import STATUS_LIVE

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


def test_wrap_text_breaks_at_the_limit() -> None:
    def fits(line: str) -> bool:
        return len(line) <= 10

    assert app._wrap_text("short", fits) == "short"
    assert app._wrap_text("hello ", fits) == "hello "
    assert app._wrap_text("hello world", fits) == "hello\nworld"
    assert app._wrap_text("abcdefghijk", fits) == "abcdefghij\nk"
    tight = lambda line: len(line) <= 5
    assert app._wrap_text("abcdefghijk", tight) == "abcde\nfghij\nk"
    assert app._wrap_text("one\ntwo", fits) == "one\ntwo"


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
        lambda: tuple(node.user_data("filed_light") or ())[:3] == STATUS_LIVE[:3],
        message="filed lamp to light",
    )
    text = str(node.get("chat"))
    assert text == "fix the flicker"
    assert "Login flicker" not in text
    assert "#12" not in text


@pytest.mark.canvas
def test_enter_without_a_cable_leaves_the_lamp_off(harness) -> None:
    node = harness.drop("git_issue_builder")
    node.set("chat", "fix the flicker")
    node.fire("chat")
    assert tuple(node.user_data("filed_light") or ())[:3] != STATUS_LIVE[:3]
    assert node.get("chat") == "fix the flicker"


@pytest.mark.canvas
def test_long_text_wraps_inside_the_box(harness) -> None:
    import dearpygui.dearpygui as dpg

    node = harness.drop("git_issue_builder")
    node.set("chat", "n" * 80)
    node.fire("chat")
    text = str(node.get("chat"))
    assert "\n" in text
    width = float(dpg.get_item_configuration(node.tag("chat"))["width"])
    limit = app._text_limit(width)
    font = dpg.get_item_font(node.tag("chat")) or app._font_for(width)
    for line in text.split("\n"):
        size = dpg.get_text_size(line, font=font) if line else (0, 0)
        assert size[0] <= limit + 0.5
