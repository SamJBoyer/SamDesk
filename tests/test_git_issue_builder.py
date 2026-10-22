"""Git Issue Builder: define a chat request and open it as a GitHub issue."""

from __future__ import annotations

import pytest
from samdesk_contracts.cables import pin_tag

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
    assert app._next_request("fix the flicker", "fix the flicker", "fix the flicker") == (
        "fix the flicker"
    )
    assert app._next_request("fix the button", "fix the flicker", "fix the flicker") == (
        "fix the button"
    )
    assert app._next_request("fix the flicker", "fix the flicker", "") == ""
    assert app._next_request("", "", "see the attached photo") == "see the attached photo"


def test_request_to_send_files_a_photo_on_a_settled_draft() -> None:
    assert app._request_to_send("fix the flicker", "fix the flicker", "", 1) == (
        "fix the flicker"
    )
    assert app._request_to_send("", "", "", 1) == app._PHOTO_ONLY
    assert app._request_to_send("fix the flicker", "fix the flicker", "", 0) == ""


def test_visual_wrap_stays_off_before_the_context() -> None:
    assert app._enable_visual_wrap("missing") is False


def test_wrap_is_stable() -> None:
    once = app._wrap("word " * 80)
    assert app._wrap(once) == once


def test_review_prompt_reads_the_cabled_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    def ask(prompt: str, model: str, cwd: str, **_kwargs) -> str:
        assert "fix the flicker" in prompt
        assert cwd == "/tmp/widgets"
        assert model == "grok-4.7"
        return "VERDICT: gaps\nFINDINGS:\n- which login form\n"

    monkeypatch.setattr(app, "_repo_cwd", lambda url: "/tmp/widgets")
    monkeypatch.setattr(app, "_ask_model", ask)
    review = app._review_prompt("fix the flicker", GIT_URL, model="grok-4.7")
    assert review.verdict == "gaps"
    assert review.findings == ("which login form",)
    assert review.cwd == "/tmp/widgets"


def test_chosen_model_falls_back() -> None:
    assert app._chosen_model("grok-4.7") == "grok-4.7"
    assert app._chosen_model("nope") == app.DEFAULT_MODEL


def test_lamp_blinks_while_filing_and_holds_when_open() -> None:
    on = app._lamp_color(app.LAMP_WORKING, 0.0)
    off = app._lamp_color(app.LAMP_WORKING, app.LAMP_BLINK_SEC)
    assert on != off
    assert app.STATUS_PENDING in (on, off)
    assert app._lamp_color(app.LAMP_GOOD, 0.0) == app._lamp_color(app.LAMP_GOOD, 3.0)
    assert app._lamp_color(app.LAMP_READY, 0.0) == app.COLOR_OK
    assert app._lamp_color(app.LAMP_GAPS, 0.0) == app.STATUS_WARN
    assert app._lamp_color(app.LAMP_BAD, 0.0) == app.COLOR_ERR
    assert app._lamp_color(app.LAMP_IDLE, 0.0) == app.COLOR_DIM


def test_attachment_url_reads_the_upload_href() -> None:
    url = "https://github.com/user-attachments/assets/abc"
    assert app._attachment_url({"href": url}) == url
    assert app._attachment_url({"payload": {"url": url}}) == url


def test_parse_review_reads_ok_and_gaps() -> None:
    assert app._parse_review("VERDICT: ok\nFINDINGS:\n(none)\n") == ("ok", ())
    verdict, findings = app._parse_review(
        "VERDICT: gaps\nFINDINGS:\n- which login form\n- what counts as fixed\n"
    )
    assert verdict == "gaps"
    assert findings == ("which login form", "what counts as fixed")
    assert app._parse_review("just a thought")[0] == "gaps"


def test_file_request_opens_the_defined_issue(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "test-token")
    calls: list[tuple] = []

    def define(request: str, model: str = app.DEFAULT_MODEL, *, cwd: str = "") -> tuple[str, str]:
        assert request == "fix the flicker"
        assert model == "grok-4.7"
        assert cwd == "/tmp/widgets"
        return "Login flicker", "The first frame paints early."

    def github(method: str, path: str, *, body=None, **_extra):
        calls.append((method, path, body))
        return True, {"number": 12, "title": body["title"]}, ""

    monkeypatch.setattr(app, "_define_issue", define)
    monkeypatch.setattr(app, "_repo_cwd", lambda url: "/tmp/widgets")
    monkeypatch.setattr(app, "github_request", github)

    filed = app._file_request("fix the flicker", GIT_URL, model="grok-4.7")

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

    def define(_request: str, _model: str = app.DEFAULT_MODEL, **_kwargs) -> tuple[str, str]:
        raise RuntimeError("model")

    def github(*_args, **_kwargs):
        raise AssertionError("github")

    monkeypatch.setattr(app, "_define_issue", define)
    monkeypatch.setattr(app, "_repo_cwd", lambda url: "/tmp/widgets")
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

    def define(_request: str, _model: str = app.DEFAULT_MODEL, **_kwargs) -> tuple[str, str]:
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

    def define(_request: str, _model: str = app.DEFAULT_MODEL, **_kwargs) -> tuple[str, str]:
        state["closed"] = True
        return "Login flicker", "The first frame paints early."

    def github(*_args, **_kwargs):
        calls.append("github")
        return True, {"number": 12}, ""

    monkeypatch.setattr(app, "_define_issue", define)
    monkeypatch.setattr(app, "_repo_cwd", lambda url: "/tmp/widgets")
    monkeypatch.setattr(app, "github_request", github)

    with pytest.raises(app._Closed):
        app._file_request("fix the flicker", GIT_URL, closed=lambda: state["closed"])
    assert calls == []


def test_file_request_does_not_open_if_the_node_closes_during_upload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GH_TOKEN", "test-token")
    state = {"closed": False}
    calls: list[str] = []

    def define(_request: str, _model: str = app.DEFAULT_MODEL, **_kwargs) -> tuple[str, str]:
        return "Login flicker", "The first frame paints early."

    def attach(*_args, **_kwargs):
        state["closed"] = True
        return "![photo](https://example.test/a.png)"

    def github(*_args, **_kwargs):
        calls.append("github")
        return True, {"number": 12}, ""

    monkeypatch.setattr(app, "_define_issue", define)
    monkeypatch.setattr(app, "_repo_cwd", lambda url: "/tmp/widgets")
    monkeypatch.setattr(app, "_attach_pictures", attach)
    monkeypatch.setattr(app, "github_request", github)

    with pytest.raises(app._Closed):
        app._file_request(
            "fix the flicker",
            GIT_URL,
            pictures=[(b"png", "image/png")],
            closed=lambda: state["closed"],
        )
    assert calls == []


def test_a_plain_draft_is_the_request() -> None:
    node = app.IssueBuilder({"DRAFT": "fix the flicker"})
    assert node._shown == ""
    assert app._next_request(node._draft, node._shown, node._pending) == "fix the flicker"


def test_a_settled_failure_retries_and_a_settled_issue_does_not() -> None:
    failed = "fix the flicker\n\nblocked — unplugged"
    node = app.IssueBuilder(
        {"DRAFT": failed, "PENDING": "fix the flicker", "SETTLED": "1"}
    )
    assert app._next_request(failed, node._shown, node._pending) == "fix the flicker"

    done = app.IssueBuilder({"DRAFT": "fix the flicker", "SETTLED": "1"})
    assert app._next_request("fix the flicker", done._shown, done._pending) == ""


def test_paste_keeps_a_clipboard_photo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        app, "_clipboard_image", lambda: (b"\x89PNG\r\n\x1a\n", "image/png")
    )
    node = app.IssueBuilder()
    assert node._take_clipboard_photo() is True
    assert node._photos == [(b"\x89PNG\r\n\x1a\n", "image/png")]


def test_file_request_includes_pasted_photos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "test-token")
    calls: list[tuple] = []

    def define(request: str, model: str = app.DEFAULT_MODEL, **_kwargs) -> tuple[str, str]:
        assert request == "fix the flicker"
        return "Login flicker", "The first frame paints early."

    def attach(owner: str, repo: str, pictures) -> str:
        assert (owner, repo) == ("acme", "widgets")
        assert pictures[0][1] == "image/png"
        return "![photo](https://github.com/user-attachments/assets/abc)"

    def github(method: str, path: str, *, body=None, **_extra):
        calls.append((method, path, body))
        return True, {"number": 12}, ""

    monkeypatch.setattr(app, "_define_issue", define)
    monkeypatch.setattr(app, "_repo_cwd", lambda url: "/tmp/widgets")
    monkeypatch.setattr(app, "_attach_pictures", attach)
    monkeypatch.setattr(app, "github_request", github)

    filed = app._file_request(
        "fix the flicker",
        GIT_URL,
        pictures=[(b"\x89PNG\r\n\x1a\n", "image/png")],
    )
    assert "![photo](https://github.com/user-attachments/assets/abc)" in filed.body
    assert calls[0][2]["body"].endswith(
        "![photo](https://github.com/user-attachments/assets/abc)"
    )


def test_attach_pictures_embeds_the_upload_url(monkeypatch: pytest.MonkeyPatch) -> None:
    def github(method: str, path: str, *, body=None, **_extra):
        assert method == "GET"
        assert path == "/repos/acme/widgets"
        return True, {"id": 9}, ""

    def upload(repo_id: int, data: bytes, mime: str, name: str) -> str:
        assert repo_id == 9
        assert data.startswith(b"\x89PNG")
        assert mime == "image/png"
        assert name == "photo-1.png"
        return "https://github.com/user-attachments/assets/abc"

    monkeypatch.setattr(app, "github_request", github)
    monkeypatch.setattr(app, "_upload_attachment", upload)
    text = app._attach_pictures(
        "acme", "widgets", [(b"\x89PNG\r\n\x1a\n", "image/png")]
    )
    assert text == "![photo](https://github.com/user-attachments/assets/abc)"


@pytest.mark.canvas
def test_enter_defines_and_files_on_the_git_sink(monkeypatch, harness) -> None:
    import threading

    import dearpygui.dearpygui as dpg

    git = harness.drop("git")
    node = harness.drop("git_issue_builder")
    git.type_into("git_url", GIT_URL)
    harness.board.on_link(
        "graph_editor",
        (
            pin_tag(git.tag_prefix, "git", "out"),
            pin_tag(node.tag_prefix, "git", "in"),
        ),
    )
    harness.pump(3)

    hold = threading.Event()
    calls: list[tuple] = []

    def review(request: str, repo_url: str, *, model: str = app.DEFAULT_MODEL, closed=None):
        assert request == "fix the flicker"
        assert repo_url == GIT_URL
        assert model == "grok-4.7"
        return app.Review("ok", (), request, "/tmp/widgets")

    def define(request: str, model: str = app.DEFAULT_MODEL, **_kwargs) -> tuple[str, str]:
        assert request == "fix the flicker"
        assert model == "grok-4.7"
        hold.wait(timeout=3)
        return "Login flicker", "The first frame paints early."

    def github(method: str, path: str, *, body=None, **_extra):
        calls.append((method, path, body))
        assert method == "POST"
        assert path == "/repos/acme/widgets/issues"
        assert body["title"] == "Login flicker"
        return True, {"number": 12}, ""

    monkeypatch.setenv("GH_TOKEN", "test-token")
    monkeypatch.setattr(app, "_review_prompt", review)
    monkeypatch.setattr(app, "_define_issue", define)
    monkeypatch.setattr(app, "_repo_cwd", lambda url: "/tmp/widgets")
    monkeypatch.setattr(app, "github_request", github)

    assert "grok-4.7" in node.items("model")
    node.select("model", "grok-4.7")
    node.set("chat", "fix the flicker")
    node.fire("check")
    harness.wait_until(
        lambda: node.user_data("stat") == app.LAMP_READY,
        message="the light to show a clean check",
    )
    assert str(node.get("findings")) == "(none)"
    node.fire("file")
    harness.wait_until(
        lambda: node.user_data("stat") == app.LAMP_WORKING,
        message="the light to blink while the issue is filing",
    )
    first = tuple(dpg.get_item_configuration(node.tag("stat")).get("fill") or ())
    harness.wait_until(
        lambda: tuple(dpg.get_item_configuration(node.tag("stat")).get("fill") or ())
        != first,
        timeout=2,
        message="the filing light to blink",
    )
    hold.set()
    harness.wait_until(
        lambda: node.user_data("stat") == app.LAMP_GOOD,
        message="the light to stay on once the issue is open",
    )
    text = str(node.get("chat"))
    assert text == "fix the flicker"
    assert "Login flicker" not in text
    assert "#12" not in text
    node.fire("chat")
    harness.pump(4)
    assert len(calls) == 1
    saved = app.read_parameters(node.tag_prefix)
    assert saved["MODEL"] == "grok-4.7"
    restored = app.IssueBuilder(saved)
    assert app._next_request(saved["DRAFT"], restored._shown, restored._pending) == ""


@pytest.mark.canvas
def test_enter_without_a_cable_stays_on_the_node(harness) -> None:
    node = harness.drop("git_issue_builder")
    long = (
        "the login form flickers on the first paint because styles land "
        "after the frame and the button jumps"
    )
    node.set("chat", long)
    harness.pump(2)
    shown = str(node.get("chat"))
    live = app._LIVE[node.tag_prefix]
    if live._visual_wrap:
        assert shown == long
    else:
        assert "\n" in shown
        budget = app._line_budget()
        for line in shown.splitlines():
            assert line == "" or not app._too_wide(line, budget, None)
    node.set("chat", "fix the flicker")
    node.fire("chat")
    assert str(node.get("chat")) == "fix the flicker"
    assert node.user_data("stat") == app.LAMP_BAD
    saved = app.read_parameters(node.tag_prefix)
    assert saved["PENDING"] == "fix the flicker"
    assert saved["SETTLED"] == "1"
    restored = app.IssueBuilder(saved)
    assert (
        app._next_request(saved["DRAFT"], restored._shown, restored._pending)
        == "fix the flicker"
    )
