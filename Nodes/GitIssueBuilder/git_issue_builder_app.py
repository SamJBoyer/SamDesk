"""Git Issue Builder — a chat that defines a request and files a GitHub issue."""

from __future__ import annotations

import queue
import re
import tempfile
import threading
from pathlib import Path
from typing import Mapping, NamedTuple, Optional

import dearpygui.dearpygui as dpg
from megadesk_contracts import clear_fe_error, layout, log_fe_error
from megadesk_contracts.cables import add_git_pin, connected_git_url, current_graph
from megadesk_contracts.human_gate import (
    github_request,
    parse_github_repo,
    resolve_github_token,
)
from megadesk_contracts.parameters import coerce_parameters

# Dear PyGui segfaults if asked about items before create_context. Preview
# fixtures run at import time, so the wrap path has to know the context
# exists without calling into Dear PyGui to find out.
_DPG_LIVE = False
_raw_create_context = dpg.create_context
_raw_destroy_context = dpg.destroy_context


def _create_context(*args, **kwargs):
    global _DPG_LIVE
    result = _raw_create_context(*args, **kwargs)
    _DPG_LIVE = True
    return result


def _destroy_context(*args, **kwargs):
    global _DPG_LIVE
    try:
        return _raw_destroy_context(*args, **kwargs)
    finally:
        _DPG_LIVE = False


dpg.create_context = _create_context
dpg.destroy_context = _destroy_context

PARAM_DRAFT = "DRAFT"
PARAM_PENDING = "PENDING"
PARAM_SETTLED = "SETTLED"
DEFAULT_MODEL = "composer-2.5"
_TOKEN_MISSING = "GH_TOKEN or GITHUB_TOKEN is not set"

TEXT_W = layout.W_XL
TEXT_H = 300
DEFAULT_WIDTH = TEXT_W + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = TEXT_H + 2 * layout.NODE_PADDING[1]

_LIVE: dict[str, "IssueBuilder"] = {}

_PROMPT = """\
Define this request as one GitHub issue. Reply with text only, in exactly this shape:

TITLE: <one line>
BODY:
<issue body>

Request:
{request}
"""

def _label(name: str) -> str:
    """A title or body label, including bold and heading marks models add.

    ``**TITLE:**`` puts the colon inside the bold. ``**TITLE**:`` puts it
    outside. Both are one label.
    """
    return (
        rf"(?:[#>\-]{{0,3}}\s*)?(?:\*\*|__)?"
        rf"{name}"
        rf"(?:\*\*|__)?\s*:\s*(?:\*\*|__)?"
    )


# Models often bold the labels or put a sentence in front of them.
_TITLE_BODY = re.compile(
    rf"(?is)(?:^|\n)\s*{_label('title')}\s*(.+?)\n+\s*{_label('body')}\s*(.*)\Z",
)


class _Closed(Exception):
    """The node went away before the issue was opened."""


class Filed(NamedTuple):
    title: str
    body: str
    number: int
    request: str


def _model_cwd() -> str:
    path = Path(tempfile.gettempdir()) / "megadesk-issue-builder"
    path.mkdir(exist_ok=True)
    return str(path)


def _unwrap_fence(raw: str) -> str:
    lines = raw.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _strip_fence(text: str) -> str:
    raw = (text or "").strip()
    if raw.startswith("```"):
        return _unwrap_fence(raw)
    # A preamble, then one fenced issue. A code sample in the body stays put
    # unless that sample itself has a title and a body.
    fenced = re.search(r"```[^\n]*\n(.*?)```", raw, re.DOTALL)
    if fenced and _TITLE_BODY.search(fenced.group(1)):
        return fenced.group(1).strip()
    return raw


def _one_line(text: str) -> str:
    line = " ".join((text or "").split())
    if len(line) > 200:
        return line[:199].rstrip() + "…"
    return line


def _label_value(line: str, name: str) -> str | None:
    match = re.match(
        rf"(?is)\s*{_label(name)}\s*(.*?)\s*$",
        line,
    )
    if match is None:
        return None
    return match.group(1).strip()


def _parse_issue(text: str, fallback: str) -> tuple[str, str]:
    raw = _strip_fence(text)
    title = ""
    body = ""
    match = _TITLE_BODY.search(raw)
    if match:
        title = match.group(1).strip()
        body = match.group(2).strip()
    else:
        lines = raw.splitlines()
        for index, line in enumerate(lines):
            found = _label_value(line, "title")
            if found is None:
                continue
            title = found
            rest = lines[index + 1 :]
            if rest and _label_value(rest[0], "body") is not None:
                rest = rest[1:]
            body = "\n".join(rest).strip()
            break
        else:
            kept = [line.strip() for line in lines if line.strip()]
            if kept:
                title = kept[0]
                body = "\n".join(kept[1:]).strip()
    title = _one_line(title) or _one_line(fallback)
    if not title:
        raise RuntimeError("empty")
    if not body:
        body = (fallback or "").strip() or title
    return title, body


def _define_issue(request: str) -> tuple[str, str]:
    """Ask the model for a title and body. No tools, so it only returns text."""
    request = (request or "").strip()
    if not request:
        raise RuntimeError("empty")
    try:
        from cursor_sdk import Agent, AgentOptions, LocalAgentOptions
    except ImportError as exc:
        raise RuntimeError("no model") from exc
    try:
        result = Agent.prompt(
            _PROMPT.format(request=request),
            AgentOptions(
                model=DEFAULT_MODEL,
                local=LocalAgentOptions(cwd=_model_cwd()),
                tools=[],
            ),
        )
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError("model") from exc
    status = str(getattr(result, "status", "") or "")
    if status and status != "finished":
        raise RuntimeError("model")
    return _parse_issue(str(getattr(result, "result", "") or ""), request)


def _short(err: str) -> str:
    text = " ".join((err or "failed").split())
    if len(text) > 48:
        return text[:47].rstrip() + "…"
    return text or "failed"


def _file_request(request: str, repo_url: str, *, closed=None) -> Filed:
    """Define ``request`` and open it on ``repo_url``.

    ``closed`` is checked before the model runs and again before the issue
    is opened, so a node that shut down during the wait does not open it.
    """
    request = (request or "").strip()
    if not request:
        raise RuntimeError("empty")
    url = (repo_url or "").strip()
    if not url:
        raise RuntimeError("unplugged")
    parsed = parse_github_repo(url)
    if parsed is None:
        raise RuntimeError("unread")
    if not resolve_github_token():
        raise RuntimeError(_TOKEN_MISSING)
    if closed is not None and closed():
        raise _Closed()
    title, body = _define_issue(request)
    if closed is not None and closed():
        raise _Closed()
    owner, repo = parsed
    ok, payload, err = github_request(
        "POST",
        f"/repos/{owner}/{repo}/issues",
        body={"title": title, "body": body},
    )
    if not ok or not isinstance(payload, dict):
        raise RuntimeError(_short(err or "github"))
    try:
        number = int(payload["number"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("github") from exc
    return Filed(title=title, body=body, number=number, request=request)


def _norm(text: str) -> str:
    return (text or "").replace("\r\n", "\n").strip()


def _next_request(text: str, shown: str, pending: str) -> str:
    """The request to send. An unchanged failure retries ``pending``."""
    text = _norm(text)
    shown = _norm(shown)
    pending = _norm(pending)
    if not text:
        return ""
    if shown and text == shown:
        return pending
    if shown and text.startswith(shown):
        return text[len(shown) :].strip()
    return text


def _wrap_zoom() -> float:
    bus = current_graph()
    if bus is None:
        return 1.0
    try:
        zoom = float(bus.zoom)
    except (TypeError, ValueError):
        return 1.0
    return zoom if zoom > 0 else 1.0


def _wrap_font() -> str | None:
    if not _DPG_LIVE:
        return None
    size = max(8, int(round(16 * _wrap_zoom())))
    tag = f"font_node_{size}"
    try:
        if dpg.does_item_exist(tag):
            return tag
        if dpg.does_item_exist("font_body"):
            return "font_body"
    except Exception:
        return None
    return None


def _line_budget() -> float:
    """Text width inside the chat field, in the same pixels as the live font."""
    inner = TEXT_W - 2 * layout.FRAME_PADDING[0] - 6
    return max(48.0, inner * _wrap_zoom())


def _text_px(text: str, font: str | None) -> float | None:
    if not text:
        return 0.0
    if not _DPG_LIVE:
        return None
    try:
        kwargs = {"font": font} if font else {}
        size = dpg.get_text_size(text, **kwargs)
    except Exception:
        return None
    if not size:
        return None
    return float(size[0])


def _too_wide(text: str, budget: float, font: str | None) -> bool:
    width = _text_px(text, font)
    if width is None:
        return len(text) * 8.0 > budget
    return width > budget


def _chunks(word: str, budget: float, font: str | None) -> list[str]:
    if not _too_wide(word, budget, font):
        return [word]
    parts: list[str] = []
    rest = word
    while rest and _too_wide(rest, budget, font) and len(parts) < 40:
        lo, hi = 1, len(rest) - 1
        best = 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if _too_wide(rest[:mid], budget, font):
                hi = mid - 1
            else:
                best = mid
                lo = mid + 1
        parts.append(rest[:best])
        rest = rest[best:]
    if rest:
        parts.append(rest)
    return parts


def _wrap_line(line: str, budget: float, font: str | None) -> str:
    words = line.split()
    if not words:
        return ""
    rows: list[str] = []
    current = ""
    for word in words:
        for part in _chunks(word, budget, font):
            trial = part if not current else f"{current} {part}"
            if current and _too_wide(trial, budget, font):
                rows.append(current)
                current = part
            else:
                current = trial
    if current:
        rows.append(current)
    return "\n".join(rows)


def _wrap(text: str) -> str:
    """Break long lines so the chat field does not clip them."""
    budget = _line_budget()
    font = _wrap_font()
    return "\n".join(
        _wrap_line(line, budget, font) for line in (text or "").splitlines()
    )


def _pending_text(request: str) -> str:
    return _wrap(f"{request}\n\n…")


def _error_text(request: str, note: str) -> str:
    line = f"blocked — {note}"
    return _wrap(f"{request}\n\n{line}" if request else line)


def _filed_text(filed: Filed) -> str:
    return _wrap(
        f"{filed.request}\n\n{filed.title}\n\n{filed.body}\n\n#{filed.number}"
    )


class IssueBuilder:
    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        values = coerce_parameters(parameters)
        self._draft = values.get(PARAM_DRAFT, "")
        self._root_tag = "primary"
        self._layout = layout.LayoutScope()
        self._ui_queue: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._busy = False
        # A captured result keeps the chat as what we wrote, so Enter retries
        # the request instead of filing the result text.
        self._pending = values.get(PARAM_PENDING, "")
        self._shown = self._draft if values.get(PARAM_SETTLED, "") == "1" else ""

    def _tag(self, suffix: str) -> str:
        return f"{self._root_tag}::{suffix}"

    def build_ui(
        self,
        parent: str,
        *,
        tag_prefix: str,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        self._root_tag = tag_prefix
        _ = width, height

        git_pin = add_git_pin(tag_prefix, role="in", node="git_issue_builder", caption="")
        for spacer in dpg.get_item_children(git_pin, 1) or ():
            dpg.configure_item(spacer, show=False)
        self._seat_pin(git_pin)
        layout.tooltip(git_pin, "git sink")

        with self._layout, dpg.node_attribute(
            parent=parent, attribute_type=dpg.mvNode_Attr_Static
        ) as body:
            dpg.bind_item_theme(body, layout.node_body_theme())
            dpg.add_input_text(
                parent=body,
                tag=self._tag("chat"),
                multiline=True,
                width=TEXT_W,
                height=TEXT_H,
                default_value=self._draft,
                hint="request",
                on_enter=True,
                ctrl_enter_for_new_line=True,
                callback=self._on_submit,
            )
            self._layout.record(self._tag("chat"), TEXT_W, TEXT_H)
            layout.tooltip(self._tag("chat"), "request. enter defines it and files a git issue")

        dpg.set_item_user_data(parent, self.attach())
        _LIVE[tag_prefix] = self

    def _seat_pin(self, pin: str) -> None:
        """Park the GIT sink on the top edge, above the chat."""
        node = self._root_tag
        if not dpg.does_item_exist(node) or not dpg.does_item_exist(pin):
            return
        children = dpg.get_item_children(node, slot=1) or []
        if not children:
            return
        dpg.move_item(pin, parent=node, before=children[0])

    def zoomable_items(self) -> list[tuple[str, float, float | None]]:
        return self._layout.zoomable_items()

    def attach(self):
        bus = current_graph()
        key = self._root_tag
        if bus is not None:
            bus.attach(
                key,
                evaluate=self.evaluate,
                apply_zoom=self._layout.apply_zoom,
                zoomable=self.zoomable_items(),
            )

        def close() -> None:
            self.shutdown()
            live = current_graph()
            if live is not None:
                live.detach(key)

        return close

    def evaluate(self, dt: float) -> None:
        _ = dt
        self._drain()

    def file_issue(self) -> None:
        """FILE_ISSUE. Define the chat text and open it on the cabled repo."""
        if self._busy:
            return
        request = _next_request(self._read(), self._shown, self._pending)
        if not request:
            return
        url = (connected_git_url(self._root_tag) or "").strip()
        self._pending = request
        if not url:
            log_fe_error("git_issue_builder", "unplugged")
            self._show(_error_text(request, "unplugged"))
            return
        if not resolve_github_token():
            log_fe_error("git_issue_builder", _TOKEN_MISSING)
            self._show(_error_text(request, _TOKEN_MISSING))
            return
        self._busy = True
        self._show(_pending_text(request))
        self._worker = threading.Thread(
            target=self._work,
            args=(request, url),
            name="issue-builder",
            daemon=True,
        )
        self._worker.start()

    def _on_submit(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        self.file_issue()

    def _work(self, request: str, repo_url: str) -> None:
        try:
            filed = _file_request(request, repo_url, closed=self._stop.is_set)
        except _Closed:
            return
        except RuntimeError as exc:
            if self._stop.is_set():
                return
            note = str(exc) or "failed"
            log_fe_error("git_issue_builder", note, exc)
            self._ui_queue.put(("error", request, note))
            return
        except Exception as exc:
            if self._stop.is_set():
                return
            log_fe_error("git_issue_builder", "model", exc)
            self._ui_queue.put(("error", request, "model"))
            return
        if self._stop.is_set():
            return
        self._ui_queue.put(("filed", filed))

    def _drain(self) -> None:
        if self._stop.is_set():
            return
        while True:
            try:
                item = self._ui_queue.get_nowait()
            except queue.Empty:
                return
            self._busy = False
            if item[0] == "filed":
                clear_fe_error("git_issue_builder")
                filed = item[1]
                self._pending = ""
                self._show(_filed_text(filed))
            else:
                _kind, request, note = item
                self._pending = request
                self._show(_error_text(request, note))

    def _read(self) -> str:
        tag = self._tag("chat")
        if not dpg.does_item_exist(tag):
            return ""
        return dpg.get_value(tag) or ""

    def _show(self, text: str) -> None:
        tag = self._tag("chat")
        self._shown = text
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, text)

    def shutdown(self) -> None:
        self._stop.set()
        worker = self._worker
        if (
            worker is not None
            and worker.is_alive()
            and worker is not threading.current_thread()
        ):
            worker.join(timeout=0.2)
        _LIVE.pop(self._root_tag, None)


def build_ui(
    parent: str,
    *,
    tag_prefix: str,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    parameters: Optional[Mapping[str, str]] = None,
) -> None:
    IssueBuilder(parameters).build_ui(
        parent,
        tag_prefix=tag_prefix,
        width=width,
        height=height,
    )


def read_parameters(tag_prefix: str) -> dict[str, str]:
    tag = f"{tag_prefix}::chat"
    if not dpg.does_item_exist(tag):
        return {}
    text = dpg.get_value(tag) or ""
    saved = {PARAM_DRAFT: text}
    node = _LIVE.get(tag_prefix)
    # An edit since we wrote the chat is a new draft. The retry belongs to
    # the text we showed, not to whatever the user typed over it.
    if node is None or not node._shown or _norm(text) != _norm(node._shown):
        return saved
    saved[PARAM_PENDING] = node._pending
    saved[PARAM_SETTLED] = "1"
    return saved


def file_issue(tag_prefix: str) -> None:
    """FILE_ISSUE for the hosted node ``tag_prefix``."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return
    node.file_issue()


def preview_fixtures(state: str) -> Optional[dict]:
    """Fake data for ``scripts/node_preview.py``. ``None``: state does not apply."""
    if state == "empty":
        return {}
    drafts = {
        "one": "fix the login flicker",
        "long": _wrap(
            "the login form flickers on the first paint because styles land "
            "after the frame and the button jumps"
        ),
    }
    draft = drafts.get(state)
    if draft is None:
        return None
    return {"parameters": {PARAM_DRAFT: draft}}
