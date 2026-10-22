"""Git Issue Builder — a chat that defines a request and files a GitHub issue."""

from __future__ import annotations

import ctypes
import json
import queue
import re
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from importlib.metadata import version as _pkg_version
from pathlib import Path
from typing import Mapping, NamedTuple, Optional, Sequence

import dearpygui.dearpygui as dpg
from samdesk_contracts import clear_fe_error, layout, log_fe_error
from samdesk_contracts.cables import add_git_pin, connected_git_url, current_graph
from samdesk_contracts.chrome import (
    MUTED,
    STATUS_FAIL,
    STATUS_OK,
    STATUS_PENDING,
    STATUS_WARN,
    scale_rgb,
)
from samdesk_contracts.human_gate import (
    github_request,
    parse_github_repo,
    resolve_github_token,
)
from samdesk_contracts.parameters import coerce_parameters
from samdesk_contracts.repo import CloneError, clone_path, ensure_clone, is_clone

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
PARAM_MODEL = "MODEL"
PARAM_FINDINGS = "FINDINGS"
PARAM_VERDICT = "VERDICT"
PARAM_CHECKED = "CHECKED"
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
LAMP_GAPS = "gaps"
LAMP_READY = "ready"
LAMP_BLINK_SEC = 0.4
COLOR_OK = STATUS_OK
COLOR_ERR = STATUS_FAIL
COLOR_DIM = MUTED

TEXT_W = layout.W_XL
# Prompt plus a findings well: a dialog, not a single chat slab.
PROMPT_H = layout.well_height(3)
FINDINGS_H = layout.well_height(3)
TEXT_H = PROMPT_H
DEFAULT_WIDTH = TEXT_W + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = (
    layout.ROW_H
    + PROMPT_H
    + FINDINGS_H
    + layout.ROW_H
    + 3 * layout.ITEM_SPACING[1]
    + 2 * layout.NODE_PADDING[1]
)

_LIVE: dict[str, "IssueBuilder"] = {}

_PROMPT = """\
Define this request as one GitHub issue. Do not address the user. Reply with text only, in exactly this shape:

TITLE: <one line>
BODY:
<issue body>

Photos, if any, are attached to the issue separately. Do not invent image links.

The working directory is the repository. Use it only to name real files and symbols.

Request:
{request}
"""

_CHECK_PROMPT = """\
You are reviewing a work prompt before it is launched as a GitHub issue.
The working directory is the repository. Read the code. Do not edit files.
Do not address the user by name.

Decide whether the prompt is ready to launch. Look for:
- underspecified scope
- missing acceptance criteria
- ambiguous targets
- references to files, symbols, or paths that do not exist
- missing constraints (tests, branch, compatibility)

Reply with text only, in exactly this shape:

VERDICT: ok
FINDINGS:
(none)

or

VERDICT: gaps
FINDINGS:
- <one gap or question>
- <another>

Prompt:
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


class Review(NamedTuple):
    verdict: str
    findings: tuple[str, ...]
    request: str
    cwd: str


_VERDICT = re.compile(r"(?im)^\s*verdict\s*:\s*(ok|gaps|ready|yes|no)\s*$")
_FINDINGS_HEAD = re.compile(r"(?im)^\s*findings\s*:\s*$")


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


def _repo_cache_root() -> Path:
    path = Path(tempfile.gettempdir()) / "samdesk-issue-builder"
    path.mkdir(exist_ok=True)
    return path


def _public_github_url(repo_url: str) -> str:
    parsed = parse_github_repo(repo_url)
    if parsed is None:
        return (repo_url or "").strip()
    owner, repo = parsed
    return f"https://github.com/{owner}/{repo}.git"


def _clone_url(repo_url: str) -> str:
    """GitHub URL, with a token only when the clone needs one."""
    public = _public_github_url(repo_url)
    parsed = parse_github_repo(repo_url)
    token = resolve_github_token()
    if parsed is None or not token:
        return public
    owner, repo = parsed
    return f"https://x-access-token:{token}@github.com/{owner}/{repo}.git"


def _strip_clone_token(path: Path, repo_url: str) -> None:
    public = _public_github_url(repo_url)
    if not public or not is_clone(path):
        return
    try:
        subprocess.run(
            ["git", "-C", str(path), "remote", "set-url", "origin", public],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return


def _repo_cwd(repo_url: str) -> str:
    """Shallow clone of the cabled repo, reused across checks."""
    url = (repo_url or "").strip()
    if not url:
        raise RuntimeError("unplugged")
    public = _public_github_url(url)
    root = _repo_cache_root()
    dest = clone_path(public, root)
    if is_clone(dest):
        return str(dest)
    try:
        path = ensure_clone(url=_clone_url(url), root=root, name=dest.name)
    except (CloneError, ValueError) as exc:
        raise RuntimeError("unread") from exc
    _strip_clone_token(path, url)
    return str(path)


def _ask_model(
    prompt: str,
    model: str,
    cwd: str,
    *,
    tools: Optional[list] = None,
) -> str:
    try:
        from cursor_sdk import Agent, AgentOptions, LocalAgentOptions
    except ImportError as exc:
        raise RuntimeError("no model") from exc
    options: dict[str, object] = {
        "model": _chosen_model(model),
        "local": LocalAgentOptions(cwd=cwd),
    }
    if tools is not None:
        options["tools"] = tools
    try:
        result = Agent.prompt(prompt, AgentOptions(**options))
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError("model") from exc
    status = str(getattr(result, "status", "") or "")
    if status and status != "finished":
        raise RuntimeError("model")
    return str(getattr(result, "result", "") or "")


def _define_issue(
    request: str, model: str = DEFAULT_MODEL, *, cwd: str = ""
) -> tuple[str, str]:
    """Ask the model for a title and body. No tools, so it only returns text."""
    request = (request or "").strip()
    if not request:
        raise RuntimeError("empty")
    text = _ask_model(
        _PROMPT.format(request=request),
        model,
        cwd or _model_cwd(),
        tools=[],
    )
    return _parse_issue(text, request)


def _finding_line(line: str) -> str:
    text = (line or "").strip()
    if not text or text.lower() in {"(none)", "none", "-", "n/a"}:
        return ""
    text = re.sub(r"^[-*•]\s+", "", text)
    text = re.sub(r"^\d+[.)]\s+", "", text)
    return text.strip()


def _parse_review(text: str) -> tuple[str, tuple[str, ...]]:
    """``(verdict, findings)`` from a model reply. Unknown text is gaps."""
    raw = _strip_fence(text)
    verdict = "gaps"
    match = _VERDICT.search(raw)
    if match:
        token = match.group(1).lower()
        verdict = "ok" if token in {"ok", "ready", "yes"} else "gaps"
    findings: list[str] = []
    headed = _FINDINGS_HEAD.search(raw)
    body = raw[headed.end() :] if headed else raw
    if headed:
        for line in body.splitlines():
            if _VERDICT.match(line):
                continue
            item = _finding_line(line)
            if item:
                findings.append(item)
    elif not match:
        for line in raw.splitlines():
            item = _finding_line(line)
            if item:
                findings.append(item)
    if verdict == "ok" and not findings:
        return "ok", ()
    if verdict == "ok" and findings:
        return "gaps", tuple(findings)
    return "gaps", tuple(findings) if findings else ("prompt needs more detail",)


def _format_findings(findings: Sequence[str]) -> str:
    items = [item for item in findings if item]
    if not items:
        return "(none)"
    return "\n".join(f"· {item}" for item in items)


def _review_prompt(
    request: str,
    repo_url: str,
    *,
    model: str = DEFAULT_MODEL,
    closed=None,
) -> Review:
    """Read the cabled repo and list gaps in ``request``."""
    request = (request or "").strip()
    if not request:
        raise RuntimeError("empty")
    if closed is not None and closed():
        raise _Closed()
    cwd = ""
    clone_note = ""
    try:
        cwd = _repo_cwd(repo_url)
    except RuntimeError as exc:
        clone_note = str(exc) or "unread"
        cwd = _model_cwd()
    if closed is not None and closed():
        raise _Closed()
    text = _ask_model(_CHECK_PROMPT.format(request=request), model, cwd)
    if closed is not None and closed():
        raise _Closed()
    verdict, findings = _parse_review(text)
    extra: list[str] = list(findings)
    if clone_note == "unplugged":
        raise RuntimeError("unplugged")
    if clone_note == "unread":
        extra.insert(0, "could not open the repository")
        verdict = "gaps"
    return Review(verdict=verdict, findings=tuple(extra), request=request, cwd=cwd)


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


def _system_clipboard_image() -> tuple[bytes, str] | None:
    """Image bytes on the system clipboard, or nothing."""
    commands = (
        ["xclip", "-selection", "clipboard", "-t", "image/png", "-o"],
        ["xclip", "-selection", "clipboard", "-t", "image/jpeg", "-o"],
        ["xclip", "-selection", "clipboard", "-t", "image/gif", "-o"],
        ["xclip", "-selection", "clipboard", "-t", "image/webp", "-o"],
        ["wl-paste", "--type", "image/png"],
        ["wl-paste", "--type", "image/jpeg"],
    )
    for cmd in commands:
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=0.6)
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            continue
        sniffed = _sniff_image(proc.stdout)
        if proc.returncode == 0 and sniffed:
            return bytes(proc.stdout), sniffed
    return None


def _clipboard_image() -> tuple[bytes, str] | None:
    return _system_clipboard_image()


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


def _attach_pictures(
    owner: str,
    repo: str,
    pictures: Sequence[tuple[bytes, str]],
) -> str:
    """Markdown image lines for ``pictures``, uploaded onto ``owner/repo``."""
    usable = [(bytes(data), mime) for data, mime in pictures if data]
    if not usable:
        return ""
    ok, payload, err = github_request("GET", f"/repos/{owner}/{repo}")
    if not ok or not isinstance(payload, dict):
        raise RuntimeError(_short(err or "photo"))
    try:
        repo_id = int(payload["id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("photo") from exc
    lines: list[str] = []
    for index, (data, mime) in enumerate(usable, start=1):
        url = _upload_attachment(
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
    if not resolve_github_token():
        raise RuntimeError(_TOKEN_MISSING)
    if closed is not None and closed():
        raise _Closed()
    try:
        cwd = _repo_cwd(repo_url)
    except RuntimeError:
        cwd = _model_cwd()
    if closed is not None and closed():
        raise _Closed()
    title, body = _define_issue(request, model, cwd=cwd)
    if closed is not None and closed():
        raise _Closed()
    owner, repo = parsed
    if closed is not None and closed():
        raise _Closed()
    attached = _attach_pictures(owner, repo, pictures)
    if closed is not None and closed():
        raise _Closed()
    if attached:
        body = f"{body.rstrip()}\n\n{attached}"
    if closed is not None and closed():
        raise _Closed()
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


def _lamp_color(state: str, now: float) -> tuple[int, int, int, int]:
    """Idle is dim, work blinks blue, gaps are orange, ready/open stay green."""
    if state == LAMP_WORKING:
        on = int(now / LAMP_BLINK_SEC) % 2 == 0
        return STATUS_PENDING if on else scale_rgb(STATUS_PENDING, 0.28)
    if state in (LAMP_GOOD, LAMP_READY):
        return COLOR_OK
    if state == LAMP_GAPS:
        return STATUS_WARN
    if state == LAMP_BAD:
        return COLOR_ERR
    return COLOR_DIM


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


# Dear PyGui 2.3.1 does not expose ImGuiInputTextFlags_WordWrap. The flag is
# stored on the input widget; turning it on wraps long lines inside the field
# without rewriting the text. Other builds fall back to inserting newlines.
_WORD_WRAP_DPG = "2.3.1"
_GCONTEXT_VADDR = 0x767868
_REGISTRY_OFFSET = 0x138
_INPUT_FLAGS_OFFSET = 0x27C
_FLAG_ON_ENTER = 0x40
_FLAG_NO_HSCROLL = 0x8000
_FLAG_WORD_WRAP = 1 << 24
_VISUAL_WRAP_OK: Optional[bool] = None


def _readable(addr: int, size: int = 8) -> bool:
    try:
        maps = Path("/proc/self/maps").read_text().splitlines()
    except OSError:
        return False
    end_addr = addr + size
    for line in maps:
        span, perms, *_rest = line.split(maxsplit=3)
        if not perms.startswith("r"):
            continue
        start_s, end_s = span.split("-")
        start, end = int(start_s, 16), int(end_s, 16)
        if start <= addr and end_addr <= end:
            return True
    return False


def _dpg_symbol(vaddr: int) -> Optional[int]:
    """Runtime address of a Dear PyGui data symbol in this process."""
    try:
        import dearpygui._dearpygui as raw
    except Exception:
        return None
    so_path = getattr(raw, "__file__", "") or ""
    if not so_path:
        return None
    try:
        header = Path(so_path).read_bytes()[:64]
        phoff = struct.unpack_from("<Q", header, 32)[0]
        phentsize = struct.unpack_from("<H", header, 54)[0]
        phnum = struct.unpack_from("<H", header, 56)[0]
        phdrs = Path(so_path).read_bytes()[phoff : phoff + phnum * phentsize]
    except OSError:
        return None
    slide = 0
    for index in range(phnum):
        p_type, p_flags, p_offset, p_vaddr = struct.unpack_from(
            "<IIQQ", phdrs, index * phentsize
        )
        if p_type == 1 and (p_flags & 2):
            slide = p_vaddr - p_offset
            break
    try:
        maps = Path("/proc/self/maps").read_text().splitlines()
    except OSError:
        return None
    for index, line in enumerate(maps):
        if so_path not in line or "rw-p" not in line:
            continue
        span, _perms, offset, *_rest = line.split()
        start, end = (int(part, 16) for part in span.split("-"))
        file_off = int(offset, 16)
        vbase = file_off + slide
        vend = vbase + (end - start)
        if vbase <= vaddr < vend:
            return start + (vaddr - vbase)
        if index + 1 < len(maps) and "00:00 0" in maps[index + 1]:
            nxt = maps[index + 1].split()[0]
            ns, ne = (int(part, 16) for part in nxt.split("-"))
            if ns == end and vend <= vaddr < vend + (ne - ns):
                return ns + (vaddr - vend)
    return None


def _read_ptr(addr: int) -> Optional[int]:
    if not _readable(addr):
        return None
    value = ctypes.cast(addr, ctypes.POINTER(ctypes.c_void_p)).contents.value
    return int(value) if value else None


def _enable_visual_wrap(tag: str) -> bool:
    """Turn on Dear ImGui word wrap for one multiline field.

    Returns True when long lines stay inside the widget without changing the
    stored text. Returns False when this Dear PyGui build has to keep the
    newline fallback.
    """
    global _VISUAL_WRAP_OK
    if _VISUAL_WRAP_OK is False or not _DPG_LIVE:
        return False
    if not dpg.does_item_exist(tag):
        return False
    if _VISUAL_WRAP_OK is None:
        try:
            supported = _pkg_version("dearpygui") == _WORD_WRAP_DPG
        except Exception:
            supported = False
        if not supported:
            _VISUAL_WRAP_OK = False
            return False
    symbol = _dpg_symbol(_GCONTEXT_VADDR)
    ctx = _read_ptr(symbol) if symbol else None
    registry = _read_ptr(ctx + _REGISTRY_OFFSET) if ctx else None
    if not registry:
        return False
    try:
        import dearpygui._dearpygui as raw

        lib = ctypes.CDLL(raw.__file__)
        get_item = lib._Z7GetItemR14mvItemRegistryy
        get_item.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        get_item.restype = ctypes.c_void_p
        item = get_item(registry, int(dpg.get_alias_id(tag)))
    except Exception:
        _VISUAL_WRAP_OK = False
        return False
    item_addr = int(item or 0)
    flags_addr = item_addr + _INPUT_FLAGS_OFFSET
    if not item_addr or not _readable(flags_addr, 4):
        return False
    flags = ctypes.cast(flags_addr, ctypes.POINTER(ctypes.c_uint32))
    current = int(flags.contents.value)
    expected = _FLAG_ON_ENTER | _FLAG_NO_HSCROLL
    if (current & expected) != expected or current > 0x1FFFFFF:
        _VISUAL_WRAP_OK = False
        return False
    flags.contents.value = current | _FLAG_WORD_WRAP
    _VISUAL_WRAP_OK = True
    return True


def _ctrl_down() -> bool:
    if not _DPG_LIVE:
        return False
    for name in ("mvKey_LControl", "mvKey_RControl"):
        key = getattr(dpg, name, None)
        if key is None:
            continue
        try:
            if dpg.is_key_down(key):
                return True
        except Exception:
            continue
    return False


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
        self._model_choice = _chosen_model(values.get(PARAM_MODEL, ""))
        self._photos: list[tuple[bytes, str]] = []
        self._lamp = LAMP_IDLE
        self._note = ""
        # A captured result keeps submit from filing the same text again.
        # PENDING is the request a failure retries; empty means it already filed.
        self._pending = values.get(PARAM_PENDING, "")
        self._shown = self._draft if values.get(PARAM_SETTLED, "") == "1" else ""
        self._findings = values.get(PARAM_FINDINGS, "")
        self._verdict = values.get(PARAM_VERDICT, "")
        self._checked = values.get(PARAM_CHECKED, "")
        if self._verdict == "ok" and self._checked:
            self._lamp = LAMP_READY
        elif self._verdict == "gaps" and self._checked:
            self._lamp = LAMP_GAPS
        self._visual_wrap = False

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
        # Leave the sink where it was added: after the host caption, before the
        # chat attribute created below. Moving it to the front puts the model
        # row above the caption.
        layout.tooltip(git_pin, "git sink")

        with self._layout:
            # The sink is the left circle. The header sits in that attribute
            # so the cable, the model, and the status light share one row.
            head = dpg.add_group(parent=git_pin)
            dpg.bind_item_theme(head, layout.node_body_theme())
            layout.list_row(
                head,
                self._tag("head"),
                [
                    (
                        "combo",
                        layout.FLEX,
                        self._tag("model"),
                        {
                            "items": list(MODEL_OPTIONS),
                            "default_value": self._model_choice,
                            "tooltip": "model that checks the prompt and writes the issue",
                        },
                    ),
                    (
                        "lamp",
                        layout.LAMP,
                        self._tag("stat_dl"),
                        {
                            "dot": self._tag("stat"),
                            "color": COLOR_DIM,
                            "tooltip": "check the prompt against the repo before filing",
                        },
                    ),
                ],
            )
            with dpg.node_attribute(
                parent=parent, attribute_type=dpg.mvNode_Attr_Static
            ) as body:
                dpg.bind_item_theme(body, layout.node_body_theme())
                dpg.add_input_text(
                    parent=body,
                    tag=self._tag("chat"),
                    multiline=True,
                    width=TEXT_W,
                    height=PROMPT_H,
                    default_value=self._draft,
                    hint="prompt",
                    on_enter=True,
                    no_horizontal_scroll=True,
                    callback=self._on_submit,
                )
                self._layout.record(self._tag("chat"), TEXT_W, PROMPT_H)
                layout.tooltip(
                    self._tag("chat"),
                    "prompt. ctrl+enter checks it against the repo",
                )
                dpg.add_input_text(
                    parent=body,
                    tag=self._tag("findings"),
                    multiline=True,
                    readonly=True,
                    width=TEXT_W,
                    height=FINDINGS_H,
                    default_value=self._findings,
                    hint="findings",
                    no_horizontal_scroll=True,
                )
                self._layout.record(self._tag("findings"), TEXT_W, FINDINGS_H)
                layout.tooltip(
                    self._tag("findings"),
                    "gaps the check found in the prompt",
                )
                layout.list_row(
                    body,
                    self._tag("actions"),
                    [
                        (
                            "button",
                            layout.W_S,
                            self._tag("check"),
                            {
                                "label": "check",
                                "tooltip": "read the repo and list gaps in the prompt",
                                "callback": self._on_check,
                            },
                        ),
                        (
                            "button",
                            layout.FLEX,
                            self._tag("file"),
                            {
                                "label": "file",
                                "tooltip": "file the prompt as a git issue",
                                "callback": self._on_file,
                            },
                        ),
                    ],
                )
                self._visual_wrap = _enable_visual_wrap(self._tag("chat"))
                self._bind_paste(self._tag("chat"))

        dpg.set_item_user_data(parent, self.attach())
        _LIVE[tag_prefix] = self
        self._paint_lamp()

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
        if not self._visual_wrap:
            self._visual_wrap = _enable_visual_wrap(self._tag("chat"))
        self._drain()
        self._apply_wrap()
        self._follow_text()
        self._paint_lamp()

    def _ready_to_file(self) -> bool:
        return (
            self._verdict == "ok"
            and bool(self._checked)
            and _norm(self._read()) == _norm(self._checked)
        )

    def check_prompt(self) -> None:
        """CHECK_PROMPT. Read the cabled repo and list gaps in the prompt."""
        if self._busy:
            return
        self._apply_wrap()
        text = self._read()
        request = _request_to_send(text, self._shown, self._pending, len(self._photos))
        if not request:
            return
        url = (connected_git_url(self._root_tag) or "").strip()
        self._pending = request
        self._shown = _norm(text)
        if not url:
            log_fe_error("git_issue_builder", "unplugged", instance=self._root_tag)
            self._fail("unplugged")
            return
        self._busy = True
        self._lamp = LAMP_WORKING
        self._note = ""
        self._paint_lamp()
        self._write_findings("checking…")
        self._worker = threading.Thread(
            target=self._check_work,
            args=(request, url, self._model()),
            name="issue-check",
            daemon=True,
        )
        self._worker.start()

    def file_issue(self) -> None:
        """FILE_ISSUE. Define the prompt and open it on the cabled repo.

        The model does not write back into the prompt. The status light blinks
        until the issue is open, then stays lit.
        """
        if self._busy:
            return
        self._apply_wrap()
        text = self._read()
        request = _request_to_send(text, self._shown, self._pending, len(self._photos))
        if not request:
            return
        url = (connected_git_url(self._root_tag) or "").strip()
        self._pending = request
        self._shown = _norm(text)
        if not url:
            log_fe_error("git_issue_builder", "unplugged", instance=self._root_tag)
            self._fail("unplugged")
            return
        if not resolve_github_token():
            log_fe_error(
                "git_issue_builder", _TOKEN_MISSING, instance=self._root_tag
            )
            self._fail(_TOKEN_MISSING)
            return
        self._busy = True
        self._lamp = LAMP_WORKING
        self._note = ""
        self._paint_lamp()
        pictures = tuple(self._photos)
        self._worker = threading.Thread(
            target=self._work,
            args=(request, url, self._model(), pictures),
            name="issue-builder",
            daemon=True,
        )
        self._worker.start()

    def _on_submit(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        if self._ready_to_file():
            self.file_issue()
            return
        self.check_prompt()

    def _on_check(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        self.check_prompt()

    def _on_file(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        self.file_issue()

    def _bind_paste(self, chat: str) -> None:
        _ = chat
        registry = self._tag("paste")
        with dpg.handler_registry(tag=registry):
            dpg.add_key_press_handler(key=dpg.mvKey_V, callback=self._on_paste_key)

    def _on_paste_key(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        if not _ctrl_down():
            return
        chat = self._tag("chat")
        if _DPG_LIVE and dpg.does_item_exist(chat):
            try:
                focused = (
                    dpg.get_focused_item() == chat
                    or dpg.is_item_focused(chat)
                    or dpg.is_item_active(chat)
                )
            except Exception:
                focused = False
            if not focused:
                return
        self._take_clipboard_photo()

    def _take_clipboard_photo(self) -> bool:
        if len(self._photos) >= _MAX_PHOTOS:
            return False
        shot = _clipboard_image()
        if not shot:
            return False
        data, mime = shot
        if not data or len(data) > _MAX_PHOTO_BYTES:
            return False
        sniffed = _sniff_image(data) or (mime if mime.startswith("image/") else "")
        if not sniffed:
            return False
        self._photos.append((bytes(data), sniffed))
        self._refresh_photo_tip()
        return True

    def _work(
        self,
        request: str,
        repo_url: str,
        model: str,
        pictures: tuple[tuple[bytes, str], ...],
    ) -> None:
        try:
            _file_request(
                request,
                repo_url,
                model=model,
                pictures=pictures,
                closed=self._stop.is_set,
            )
        except _Closed:
            return
        except RuntimeError as exc:
            if self._stop.is_set():
                return
            note = str(exc) or "failed"
            log_fe_error("git_issue_builder", note, exc, instance=self._root_tag)
            self._ui_queue.put(("error", request, note))
            return
        except Exception as exc:
            if self._stop.is_set():
                return
            log_fe_error("git_issue_builder", "model", exc, instance=self._root_tag)
            self._ui_queue.put(("error", request, "model"))
            return
        if self._stop.is_set():
            return
        self._ui_queue.put(("filed", request))

    def _check_work(self, request: str, repo_url: str, model: str) -> None:
        try:
            review = _review_prompt(
                request,
                repo_url,
                model=model,
                closed=self._stop.is_set,
            )
        except _Closed:
            return
        except RuntimeError as exc:
            if self._stop.is_set():
                return
            note = str(exc) or "failed"
            log_fe_error("git_issue_builder", note, exc, instance=self._root_tag)
            self._ui_queue.put(("error", request, note))
            return
        except Exception as exc:
            if self._stop.is_set():
                return
            log_fe_error("git_issue_builder", "model", exc, instance=self._root_tag)
            self._ui_queue.put(("error", request, "model"))
            return
        if self._stop.is_set():
            return
        self._ui_queue.put(("review", request, review.verdict, review.findings))

    def _drain(self) -> None:
        if self._stop.is_set():
            return
        while True:
            try:
                item = self._ui_queue.get_nowait()
            except queue.Empty:
                return
            self._busy = False
            kind = item[0]
            if kind == "review":
                self._settle_review(item[1], verdict=item[2], findings=item[3])
                clear_fe_error("git_issue_builder", instance=self._root_tag)
                continue
            filed = kind == "filed"
            self._settle(item[1], ok=filed, note="" if filed else item[2])
            if filed:
                clear_fe_error("git_issue_builder", instance=self._root_tag)
                self._photos.clear()
                self._refresh_photo_tip()

    def _settle(self, request: str, *, ok: bool, note: str) -> None:
        current = _norm(self._read())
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
        self._paint_lamp()

    def _settle_review(
        self, request: str, *, verdict: str, findings: Sequence[str]
    ) -> None:
        current = _norm(self._read())
        request_n = _norm(request)
        self._shown = current if current == request_n else request_n
        self._pending = request
        self._checked = request_n
        self._verdict = "ok" if verdict == "ok" else "gaps"
        self._findings = _format_findings(findings)
        self._write_findings(self._findings)
        if self._verdict == "ok":
            self._lamp = LAMP_READY
            self._note = ""
        else:
            self._lamp = LAMP_GAPS
            self._note = "gaps"
        self._paint_lamp()

    def _fail(self, note: str) -> None:
        self._busy = False
        self._lamp = LAMP_BAD
        self._note = _short(note)
        self._paint_lamp()

    def _write_findings(self, text: str) -> None:
        if not _DPG_LIVE:
            return
        tag = self._tag("findings")
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, text)

    def _model(self) -> str:
        if not _DPG_LIVE:
            return self._model_choice
        tag = self._tag("model")
        if not dpg.does_item_exist(tag):
            return self._model_choice
        return _chosen_model(dpg.get_value(tag) or "")

    def _read(self) -> str:
        if not _DPG_LIVE:
            return ""
        tag = self._tag("chat")
        if not dpg.does_item_exist(tag):
            return ""
        return dpg.get_value(tag) or ""

    def _write(self, text: str) -> None:
        if not _DPG_LIVE:
            return
        tag = self._tag("chat")
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, text)

    def _apply_wrap(self) -> None:
        """Break a line once it would draw past the field.

        Visual word wrap already keeps the line on screen and leaves the
        user's newlines alone. The newline fallback is only for builds that
        cannot turn that wrap on.
        """
        if self._visual_wrap:
            return
        text = self._read()
        wrapped = _wrap(text)
        if wrapped == text:
            return
        if _norm(self._shown) == _norm(text):
            self._shown = wrapped
        if _norm(self._pending) == _norm(text):
            self._pending = wrapped
        self._write(wrapped)

    def _follow_text(self) -> None:
        if self._busy or self._lamp not in (LAMP_GOOD, LAMP_BAD, LAMP_GAPS, LAMP_READY):
            return
        if _norm(self._read()) == _norm(self._shown):
            return
        self._lamp = LAMP_IDLE
        self._note = ""
        self._verdict = ""
        self._checked = ""

    def _paint_lamp(self) -> None:
        if not _DPG_LIVE:
            return
        dot = self._tag("stat")
        if dpg.does_item_exist(dot):
            color = _lamp_color(self._lamp, time.monotonic())
            dpg.configure_item(dot, fill=color, color=color)
            dpg.set_item_user_data(dot, self._lamp)
        self._set_tip(f"{self._tag('stat_dl')}::hover::tip", self._lamp_tip())

    def _lamp_tip(self) -> str:
        if self._lamp == LAMP_WORKING:
            return "checking" if self._findings == "checking…" else "filing"
        if self._lamp == LAMP_READY:
            return "ready to file"
        if self._lamp == LAMP_GAPS:
            return "gaps in the prompt"
        if self._lamp == LAMP_GOOD:
            return "issue open"
        if self._lamp == LAMP_BAD:
            return self._note or "failed"
        return "check the prompt against the repo before filing"

    def _refresh_photo_tip(self) -> None:
        count = len(self._photos)
        if count == 1:
            text = "1 photo. ctrl+enter checks the prompt"
        elif count:
            text = f"{count} photos. ctrl+enter checks the prompt"
        else:
            text = "prompt. ctrl+enter checks it against the repo. paste a photo to include it"
        self._set_tip(f"{self._tag('chat')}::tip", text)

    def _set_tip(self, tip: str, text: str) -> None:
        if not _DPG_LIVE or not dpg.does_item_exist(tip):
            return
        for child in dpg.get_item_children(tip, 1) or ():
            dpg.set_value(child, text)
            return

    def shutdown(self) -> None:
        self._stop.set()
        worker = self._worker
        if (
            worker is not None
            and worker.is_alive()
            and worker is not threading.current_thread()
        ):
            worker.join(timeout=0.2)
        registry = self._tag("paste")
        if _DPG_LIVE and dpg.does_item_exist(registry):
            dpg.delete_item(registry)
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
    model_tag = f"{tag_prefix}::model"
    if dpg.does_item_exist(model_tag):
        saved[PARAM_MODEL] = _chosen_model(dpg.get_value(model_tag) or "")
    node = _LIVE.get(tag_prefix)
    # An edit since we settled the chat is a new draft. The retry belongs to
    # the text we settled, not to whatever the user typed over it.
    if node is None:
        return saved
    if node._shown or node._pending:
        if _norm(text) == _norm(node._shown):
            saved[PARAM_PENDING] = node._pending
            saved[PARAM_SETTLED] = "1"
    if node._checked and _norm(text) == _norm(node._checked):
        saved[PARAM_CHECKED] = node._checked
        saved[PARAM_VERDICT] = node._verdict
        saved[PARAM_FINDINGS] = node._findings
    return saved


def file_issue(tag_prefix: str) -> None:
    """FILE_ISSUE for the hosted node ``tag_prefix``."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return
    node.file_issue()


def check_prompt(tag_prefix: str) -> None:
    """CHECK_PROMPT for the hosted node ``tag_prefix``."""
    node = _LIVE.get(tag_prefix)
    if node is None:
        return
    node.check_prompt()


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
    saved = {"parameters": {PARAM_DRAFT: draft}}
    if state == "long":
        saved["parameters"][PARAM_FINDINGS] = (
            "· which login form\n· what counts as fixed"
        )
        saved["parameters"][PARAM_VERDICT] = "gaps"
        saved["parameters"][PARAM_CHECKED] = draft
    return saved
