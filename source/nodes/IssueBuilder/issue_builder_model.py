"""IssueBuilder model: the filing flow, with no display.

A graph runner hosts it headless; until the canvas is a viewer the canvas
hosts the same class (``samdesk_ui.hosted_model``) and ``issue_builder_app``
is its view. ``source/contracts/redis/runner.md`` ("Node model") is the
contract.

The request text is model state (``draft``, the ``DRAFT`` parameter). The
view sends each edit (``set_draft``), the model picker (``set_model``) and a
pasted photo (``add_photo``); ``FILE_ISSUE`` (Ctrl+Enter in the view) files.

One filing is a worker job (``ctx.port.submit``): the selected model writes the
issue up (no tools, text only), pasted photos are uploaded, then the issue is
opened on the REPO input's repo. The result comes back on the loop and settles
the lamp (``idle`` / ``working`` / ``good`` / ``bad``).

**Retry on capture.** ``PENDING`` is the request an unchanged failure retries
(empty once it filed, so the same text never opens a second issue). ``SETTLED``
is ``1`` when the draft is the text that was filed or failed. Both are kept in
step with ``DRAFT`` so Capture saves them, and are read back when a graph opens
(``_next_request`` / ``_request_to_send``).

**Passive copy.** Opening an issue acts outside the graph, so while a runner
hosts this member's graph the canvas copy follows the passive-copy rule
(:class:`~samdesk_contracts.runner.canvas_copy.CanvasCopy`): ``FILE_ISSUE`` on
the canvas copy files nothing and the lamp tip says
``view only · runner <graph> runs this node``. Typing, the model picker and
photos still work. A runner's copy is never passive.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Mapping, NamedTuple, Sequence

from samdesk_contracts import clear_fe_error, load_parameter_names, log_fe_error
from samdesk_contracts.actions import ActionParam, NodeAction
from samdesk_contracts.human_gate import (
    github_request,
    parse_github_repo,
    resolve_github_token,
)
from samdesk_contracts.runner.canvas_copy import CanvasCopy
from samdesk_contracts.runner.model import ModelContext, NodeModel

from issue_builder_actions import ACTIONS, PINS

NODE = "IssueBuilder"
log = logging.getLogger("samdesk.node.IssueBuilder")

PARAM_DRAFT = "DRAFT"
PARAM_PENDING = "PENDING"
PARAM_SETTLED = "SETTLED"
PARAM_MODEL = "MODEL"
MODEL_OPTIONS = ("composer-2.5", "grok-4.7", "claude-opus-5-5")
DEFAULT_MODEL = "composer-2.5"
_TOKEN_MISSING = "GH_TOKEN or GITHUB_TOKEN is not set"
_PHOTO_ONLY = "see the attached photo"
_MAX_PHOTOS = 8
_MAX_PHOTO_BYTES = 8_000_000

LAMP_IDLE = "idle"
LAMP_WORKING = "working"
LAMP_GOOD = "good"
LAMP_BAD = "bad"

IDLE_TIP = "blinks while filing · solid when the issue is open"
PASSIVE_NOTE = "view only · runner {graph} runs this node"

_PROMPT = """\
Define this request as one GitHub issue. Do not address the user. Reply with text only, in exactly this shape:

TITLE: <one line>
BODY:
<issue body>

Photos, if any, are attached to the issue separately. Do not invent image links.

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
    path = Path(tempfile.gettempdir()) / "samdesk-issue-builder"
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


def _chosen_model(value: str) -> str:
    raw = (value or "").strip()
    if raw in MODEL_OPTIONS:
        return raw
    return DEFAULT_MODEL


def _define_issue(request: str, model: str = DEFAULT_MODEL) -> tuple[str, str]:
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
                model=_chosen_model(model),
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


def _sniff_image(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return ""


def _photo_name(index: int, mime: str) -> str:
    ext = {
        "image/png": "png",
        "image/jpeg": "jpg",
        "image/gif": "gif",
        "image/webp": "webp",
    }.get(mime, "png")
    return f"photo-{index}.{ext}"


def _attachment_url(payload: object) -> str:
    """First GitHub attachment URL in an upload response."""
    if isinstance(payload, str) and payload.startswith("http"):
        return payload
    if isinstance(payload, dict):
        for key in ("href", "url", "src", "browser_download_url"):
            found = _attachment_url(payload.get(key))
            if found:
                return found
        for value in payload.values():
            found = _attachment_url(value)
            if found:
                return found
    if isinstance(payload, list):
        for item in payload:
            found = _attachment_url(item)
            if found:
                return found
    return ""


def _upload_attachment(repo_id: int, data: bytes, mime: str, name: str) -> str:
    """Upload one image. Returns the URL that renders in an issue body."""
    token = resolve_github_token()
    if not token:
        raise RuntimeError(_TOKEN_MISSING)
    query = urllib.parse.urlencode(
        {
            "name": name,
            "content_type": mime or "application/octet-stream",
            "repository_id": str(repo_id),
        }
    )
    url = f"https://uploads.github.com/user-attachments/assets?{query}"
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": mime or "application/octet-stream",
            "User-Agent": "SamDesk",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise RuntimeError("photo") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError("photo") from exc
    except TimeoutError as exc:
        raise RuntimeError("photo") from exc
    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as exc:
        raise RuntimeError("photo") from exc
    found = _attachment_url(parsed)
    if not found:
        raise RuntimeError("photo")
    return found


def _helper(io: Any, name: str) -> Any:
    """A helper by name: on ``io`` (the canvas view module) when it has one, else here.

    The view module re-exports the I/O helpers (``github_request``,
    ``_define_issue``, ...) so older tests that patch a name there still
    intercept the call. A runner passes no ``io`` and gets this module's own.
    """
    found = getattr(io, name, None) if io is not None else None
    return found if found is not None else globals()[name]


def _attach_pictures(
    owner: str,
    repo: str,
    pictures: Sequence[tuple[bytes, str]],
    *,
    io: Any = None,
) -> str:
    """Markdown image lines for ``pictures``, uploaded onto ``owner/repo``."""
    usable = [(bytes(data), mime) for data, mime in pictures if data]
    if not usable:
        return ""
    ok, payload, err = _helper(io, "github_request")("GET", f"/repos/{owner}/{repo}")
    if not ok or not isinstance(payload, dict):
        raise RuntimeError(_short(err or "photo"))
    try:
        repo_id = int(payload["id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("photo") from exc
    lines: list[str] = []
    for index, (data, mime) in enumerate(usable, start=1):
        url = _helper(io, "_upload_attachment")(
            repo_id,
            data,
            mime or "image/png",
            _photo_name(index, mime),
        )
        lines.append(f"![photo]({url})")
    return "\n".join(lines)


def _file_request(
    request: str,
    repo_url: str,
    *,
    model: str = DEFAULT_MODEL,
    pictures: Sequence[tuple[bytes, str]] = (),
    closed=None,
    io: Any = None,
) -> Filed:
    """Define ``request`` and open it on ``repo_url``.

    ``closed`` is checked before the model runs, again before pictures are
    uploaded, and again before the issue is opened. A node that shut down
    during any of those waits does not open the issue.
    Pasted photos are uploaded and appended to the body. The model reply is
    not shown to the user.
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
    if not _helper(io, "resolve_github_token")():
        raise RuntimeError(_TOKEN_MISSING)
    if closed is not None and closed():
        raise _Closed()
    title, body = _helper(io, "_define_issue")(request, model)
    if closed is not None and closed():
        raise _Closed()
    owner, repo = parsed
    if closed is not None and closed():
        raise _Closed()
    attached = _helper(io, "_attach_pictures")(owner, repo, pictures)
    if closed is not None and closed():
        raise _Closed()
    if attached:
        body = f"{body.rstrip()}\n\n{attached}"
    if closed is not None and closed():
        raise _Closed()
    ok, payload, err = _helper(io, "github_request")(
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
    """The request to send. An unchanged failure retries ``pending``.

    An unchanged success has an empty ``pending``, so submitting again does
    not open a second issue. A photo-only failure leaves the chat blank and
    still retries ``pending``.
    """
    text_n = _norm(text)
    shown_n = _norm(shown)
    pending_n = _norm(pending)
    if shown_n and text_n == shown_n:
        return pending_n
    if not text_n:
        if pending_n and not shown_n:
            return pending_n
        return ""
    return text_n


def _request_to_send(text: str, shown: str, pending: str, photos: int) -> str:
    """What submit should file, including a photo pasted onto a settled draft."""
    request = _next_request(text, shown, pending)
    if request:
        return request
    if photos and not _norm(pending):
        typed = _norm(text)
        if not _norm(shown) or typed == _norm(shown):
            return typed or _PHOTO_ONLY
    return ""




def _tip_for(lamp: str, note: str, passive: str) -> str:
    """The lamp's tooltip, computed here so a view and an MCP read agree."""
    if lamp == LAMP_WORKING:
        return "filing"
    if lamp == LAMP_GOOD:
        return "issue open"
    if lamp == LAMP_BAD:
        return note or "failed"
    return passive or IDLE_TIP


INPUTS: tuple[NodeAction, ...] = (
    NodeAction(
        name="set_draft",
        fn="issue_builder_model.set_draft",
        summary="The chat text changed (the view sends each edit). Reflowed text is the same text.",
        params=(
            ActionParam("text", "str", "The text now in the chat."),
            ActionParam(
                "rewrap",
                "bool",
                "True when this is the previous text with its lines re-broken, not an edit.",
                required=False,
            ),
        ),
        returns="nothing",
    ),
    NodeAction(
        name="set_model",
        fn="issue_builder_model.set_model",
        summary="Choose the model that writes the issue (the dropdown).",
        params=(ActionParam("model", "str", "One of the offered models; anything else is the default."),),
        returns="nothing",
    ),
    NodeAction(
        name="add_photo",
        fn="issue_builder_model.add_photo",
        summary="Keep a pasted image to upload onto the next issue.",
        params=(
            ActionParam("data", "str", "The image bytes, base64."),
            ActionParam("mime", "str", "image/png, image/jpeg, image/gif or image/webp.", required=False),
        ),
        returns="True when the image was kept.",
    ),
)


class IssueBuilderModel(CanvasCopy, NodeModel):
    """Holds the request, files it as an issue, and keeps the retry."""

    node_name = NODE
    pins = PINS
    parameter_names = load_parameter_names(__file__)
    actions = ACTIONS
    inputs = INPUTS
    PASSIVE_NOTE = PASSIVE_NOTE

    def __init__(self, ctx: ModelContext) -> None:
        super().__init__(ctx)
        values = self._parameters
        self._draft = values.get(PARAM_DRAFT, "")
        self._model_choice = _chosen_model(values.get(PARAM_MODEL, ""))
        # PENDING is the request a failure retries; empty means it already filed.
        self._pending = values.get(PARAM_PENDING, "")
        self._shown = self._draft if values.get(PARAM_SETTLED, "") == "1" else ""
        self.photos: list[tuple[bytes, str]] = []
        self._lamp = LAMP_IDLE
        self._note = ""
        self._stopped = False
        self._sync_parameters()

    # --- state ------------------------------------------------------------

    @property
    def busy(self) -> bool:
        return self._lamp == LAMP_WORKING

    def state(self) -> dict[str, Any]:
        return {
            "draft": self._draft,
            "model": self._model_choice,
            "lamp": self._lamp,
            "note": self._note,
            "tip": _tip_for(self._lamp, self._note, self.passive),
            "photos": len(self.photos),
            "pending": self._pending,
            "shown": self._shown,
            "passive": self.passive,
        }

    def restore(self, state: Mapping[str, Any]) -> None:
        """Take back the retry a crashed runner left, for the draft the parameters give.

        A filing in flight when the runner died may or may not have opened its
        issue: it comes back ``bad`` / ``interrupted`` with its request pending,
        so Ctrl+Enter retries on purpose. Nothing files by itself.
        """
        pending = str(state.get("pending") or "")
        shown = str(state.get("shown") or "")
        lamp = str(state.get("lamp") or LAMP_IDLE)
        if lamp not in (LAMP_IDLE, LAMP_WORKING, LAMP_GOOD, LAMP_BAD):
            lamp = LAMP_IDLE
        if _norm(shown) != _norm(self._draft):
            # The draft moved on since: it is a new draft, with no retry to keep.
            return
        self._pending, self._shown = pending, shown
        self._note = _short(str(state.get("note") or "")) if state.get("note") else ""
        if lamp == LAMP_WORKING:
            self._lamp, self._note = LAMP_BAD, "interrupted"
        else:
            self._lamp = lamp
        self._sync_parameters()

    def stop(self) -> None:
        """Nothing is opened after this: a filing in flight checks ``closed``."""
        self._stopped = True

    def on_parameters(self, changed: Mapping[str, str]) -> None:
        """A design command set ``DRAFT`` / ``MODEL`` / ``PENDING`` / ``SETTLED``."""
        values = self._parameters
        self._draft = values.get(PARAM_DRAFT, "")
        self._model_choice = _chosen_model(values.get(PARAM_MODEL, ""))
        self._pending = values.get(PARAM_PENDING, "")
        self._shown = self._draft if values.get(PARAM_SETTLED, "") == "1" else ""
        self._follow_text()
        self._sync_parameters()

    # --- inputs the view sends -------------------------------------------

    def set_draft(self, text: str, rewrap: bool = False) -> None:
        """View input: the chat text. A reflow (``rewrap``) keeps the settled text settled."""
        new = "" if text is None else str(text)
        if new == self._draft:
            return
        old = self._draft
        self._draft = new
        if rewrap:
            if _norm(self._shown) == _norm(old):
                self._shown = new
            if _norm(self._pending) == _norm(old):
                self._pending = new
        self._follow_text()
        self._sync_parameters()
        self.changed()

    def set_model(self, model: str) -> None:
        """View input: the model dropdown."""
        choice = _chosen_model(model)
        if choice == self._model_choice:
            return
        self._model_choice = choice
        self._sync_parameters()
        self.changed()

    def add_photo(self, data: str, mime: str = "") -> bool:
        """View input: keep one pasted image. False when refused (too many, too big, not an image)."""
        if len(self.photos) >= _MAX_PHOTOS:
            return False
        try:
            raw = base64.b64decode(str(data or ""), validate=True)
        except (binascii.Error, ValueError):
            return False
        if not raw or len(raw) > _MAX_PHOTO_BYTES:
            return False
        sniffed = _sniff_image(raw) or (mime if str(mime).startswith("image/") else "")
        if not sniffed:
            return False
        self.photos.append((raw, sniffed))
        self.changed()
        return True

    # --- the public action ------------------------------------------------

    def file_issue(self) -> None:
        """FILE_ISSUE. Define the chat text and open it on the cabled repo.

        The model does not write back into the chat. The lamp blinks until the
        issue is open, then stays lit.
        """
        if self.busy:
            return
        request = _request_to_send(self._draft, self._shown, self._pending, len(self.photos))
        if not request:
            return
        if self.acting_passive():
            # Another copy owns this member: nothing is filed, nothing is settled.
            log.info("FILE_ISSUE not sent: %s", self.passive)
            self.changed()
            return
        url = str(self.read("repo") or "").strip()
        self._pending = request
        self._shown = _norm(self._draft)
        if not url:
            log_fe_error(NODE, "unplugged", instance=self._instance())
            self._fail("unplugged")
            return
        if not self.io_name("resolve_github_token")():
            log_fe_error(NODE, _TOKEN_MISSING, instance=self._instance())
            self._fail(_TOKEN_MISSING)
            return
        self._lamp = LAMP_WORKING
        self._note = ""
        self._sync_parameters()
        self.changed()
        pictures = tuple(self.photos)
        choice = self._model_choice
        file = self.io_name("_file_request")
        self.ctx.port.submit(
            lambda: file(
                request,
                url,
                model=choice,
                pictures=pictures,
                closed=lambda: self._stopped,
            ),
            on_done=lambda _filed: self._filed(request),
            on_error=lambda exc: self._failed(request, exc),
        )

    # --- the filing's result -----------------------------------------------

    def _filed(self, request: str) -> None:
        if self._stopped:
            return
        self._settle(request, ok=True, note="")
        clear_fe_error(NODE, instance=self._instance())
        self.photos.clear()
        self.changed()

    def _failed(self, request: str, exc: BaseException) -> None:
        if self._stopped or isinstance(exc, _Closed):
            return
        # A RuntimeError carries the note ("unread", "model", a GitHub message);
        # anything else a worker raised is a model failure.
        note = (str(exc) or "failed") if isinstance(exc, RuntimeError) else "model"
        log_fe_error(NODE, note, exc, instance=self._instance())
        self._settle(request, ok=False, note=note)
        self.changed()

    def _settle(self, request: str, *, ok: bool, note: str) -> None:
        current = _norm(self._draft)
        request_n = _norm(request)
        if not current and request_n == _PHOTO_ONLY:
            self._shown = ""
        elif current == request_n:
            self._shown = current
        else:
            self._shown = request_n
        if ok:
            self._pending = ""
            self._lamp = LAMP_GOOD
            self._note = ""
        else:
            self._pending = request
            self._lamp = LAMP_BAD
            self._note = _short(note)
        self._sync_parameters()

    def _fail(self, note: str) -> None:
        self._lamp = LAMP_BAD
        self._note = _short(note)
        self._sync_parameters()
        self.changed()

    def _follow_text(self) -> None:
        """A settled lamp goes idle once the text is no longer the text it settled."""
        if self.busy or self._lamp not in (LAMP_GOOD, LAMP_BAD):
            return
        if _norm(self._draft) == _norm(self._shown):
            return
        self._lamp = LAMP_IDLE
        self._note = ""

    # --- private ----------------------------------------------------------

    def _instance(self) -> str:
        """The key ``log_fe_error`` dedupes on and a host reads back (``last_fe_error``).

        ``instance`` is the hosted tag: ``samdesk::<member_id>`` in the canvas.
        """
        member = str(self.ctx.member_id or "")
        return f"samdesk::{member}" if member else ""

    def _sync_parameters(self) -> None:
        """Keep the saved parameters in step with what is shown, as Capture reads them.

        An edit since the chat settled is a new draft: the retry belongs to the
        text it settled, not to whatever was typed over it.
        """
        values = self._parameters
        values[PARAM_DRAFT] = self._draft
        values[PARAM_MODEL] = self._model_choice
        if (self._shown or self._pending) and _norm(self._draft) == _norm(self._shown):
            values[PARAM_PENDING] = self._pending
            values[PARAM_SETTLED] = "1"
        else:
            values[PARAM_PENDING] = ""
            values[PARAM_SETTLED] = ""
