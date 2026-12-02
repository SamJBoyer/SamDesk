"""Git Issue Builder view: the chat box, the model dropdown and the lamp.

Logic lives in ``issue_builder_model``: the draft, the retry that Capture keeps,
the filing (the model writes the issue up, photos are uploaded, the issue is
opened) and the lamp's state. The view draws ``state()`` and forwards input:
each edit of the chat is ``set_draft``, a dropdown pick is ``set_model``, a
pasted photo is ``add_photo`` and Ctrl+Enter is ``FILE_ISSUE``. Word wrap and
the lamp's blink are view-only motion.

The I/O helpers the old node had here (``_define_issue``, ``github_request``,
``resolve_github_token``, ``_upload_attachment``) are re-exported, and the model
reads them back from this module (``CanvasCopy.io_name``), so a test that
patches one of these names still intercepts the filing.
"""

from __future__ import annotations

import base64
import ctypes
import struct
import subprocess
import sys
import time
from importlib.metadata import version as _pkg_version
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import dearpygui.dearpygui as dpg
from samdesk_contracts import log_fe_error  # noqa: F401 - older callers import it from here
from samdesk_ui import layout
from samdesk_ui.cables import add_repo_pin, current_graph
from samdesk_ui.hosted_model import ModelView
from samdesk_contracts.chrome import MUTED, STATUS_FAIL, STATUS_OK, STATUS_PENDING, scale_rgb

import issue_builder_model as _model
from issue_builder_model import (  # noqa: F401 - re-exported for older callers and tests
    _MAX_PHOTO_BYTES,
    _MAX_PHOTOS,
    _PHOTO_ONLY,
    _PROMPT,
    _TOKEN_MISSING,
    DEFAULT_MODEL,
    LAMP_BAD,
    LAMP_GOOD,
    LAMP_IDLE,
    LAMP_WORKING,
    MODEL_OPTIONS,
    PARAM_DRAFT,
    PARAM_MODEL,
    PARAM_PENDING,
    PARAM_SETTLED,
    Filed,
    IssueBuilderModel,
    _attachment_url,
    _chosen_model,
    _Closed,
    _define_issue,
    _next_request,
    _norm,
    _one_line,
    _parse_issue,
    _photo_name,
    _request_to_send,
    _short,
    _sniff_image,
    _upload_attachment,
    github_request,
    parse_github_repo,
    resolve_github_token,
)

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

LAMP_BLINK_SEC = 0.4
COLOR_OK = STATUS_OK
COLOR_ERR = STATUS_FAIL
COLOR_DIM = MUTED

TEXT_W = layout.W_XL
# Four text rows. The old 300px well was a blank slab beside the other nodes.
TEXT_H = layout.well_height(4)
DEFAULT_WIDTH = TEXT_W + 2 * layout.NODE_PADDING[0]
DEFAULT_HEIGHT = (
    layout.ROW_H + layout.ITEM_SPACING[1] + TEXT_H + 2 * layout.NODE_PADDING[1]
)

_LIVE: dict[str, "IssueBuilder"] = {}


def _attach_pictures(
    owner: str,
    repo: str,
    pictures: Sequence[tuple[bytes, str]],
) -> str:
    """Markdown image lines for ``pictures``, uploaded onto ``owner/repo``."""
    return _model._attach_pictures(owner, repo, pictures, io=sys.modules[__name__])


def _file_request(
    request: str,
    repo_url: str,
    *,
    model: str = DEFAULT_MODEL,
    pictures: Sequence[tuple[bytes, str]] = (),
    closed=None,
) -> Filed:
    """Define ``request`` and open it on ``repo_url`` (``issue_builder_model._file_request``).

    The helpers it calls resolve on this module first, so a test that patches
    ``_define_issue`` or ``github_request`` here intercepts them.
    """
    return _model._file_request(
        request,
        repo_url,
        model=model,
        pictures=pictures,
        closed=closed,
        io=sys.modules[__name__],
    )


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


def _lamp_color(state: str, now: float) -> tuple[int, int, int, int]:
    """Idle is dim, filing blinks blue, an open issue stays green, a failure is red."""
    if state == LAMP_WORKING:
        on = int(now / LAMP_BLINK_SEC) % 2 == 0
        return STATUS_PENDING if on else scale_rgb(STATUS_PENDING, 0.28)
    if state == LAMP_GOOD:
        return COLOR_OK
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




class IssueBuilder(ModelView):
    model_class = IssueBuilderModel

    def __init__(self, parameters: Optional[Mapping[str, str]] = None) -> None:
        super().__init__(parameters)
        state = self.state()
        # What the widgets were last given or last sent, so an edit that fired
        # no callback (a test or a tool's ``set_value``) is found by comparing.
        self._sent = str(state["draft"])
        self._sent_model = str(state["model"])
        self._lamp_now = str(state["lamp"])
        self._drawn_tip: Optional[str] = None
        self._drawn_photos: Optional[int] = None
        self._visual_wrap = False

    def _hosted_options(self) -> dict[str, Any]:
        # The model resolves ``_file_request``, ``resolve_github_token`` ... on
        # this module first, so tests that patch them here still intercept.
        return {"io": sys.modules[__name__]}

    # --- older names: the model's state --------------------------------------

    @property
    def _draft(self) -> str:
        return str(self.state()["draft"])

    @property
    def _shown(self) -> str:
        return str(self.state()["shown"])

    @property
    def _pending(self) -> str:
        return str(self.state()["pending"])

    @property
    def _lamp(self) -> str:
        return str(self.state()["lamp"])

    @property
    def _note(self) -> str:
        return str(self.state()["note"])

    @property
    def _busy(self) -> bool:
        return self._lamp == LAMP_WORKING

    @property
    def _model_choice(self) -> str:
        return str(self.state()["model"])

    @property
    def _photos(self) -> list[tuple[bytes, str]]:
        return self.model.photos  # type: ignore[attr-defined]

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
        state = self.state()
        self._sent = str(state["draft"])
        self._sent_model = str(state["model"])

        repo_pin = add_repo_pin(tag_prefix, role="in", node="IssueBuilder", caption="")
        for spacer in dpg.get_item_children(repo_pin, 1) or ():
            dpg.configure_item(spacer, show=False)
        # Leave the input where it was added: after the host caption, before the
        # chat attribute created below. Moving it to the front puts the model
        # row above the caption.
        layout.tooltip(repo_pin, "repo input")

        with self._layout:
            # The input is the left circle. The header sits in that attribute
            # so the cable, the model, and the status light share one row.
            head = dpg.add_group(parent=repo_pin)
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
                            "default_value": str(state["model"]),
                            "tooltip": "model that writes the issue",
                        },
                    ),
                    (
                        "lamp",
                        layout.LAMP,
                        self._tag("stat_dl"),
                        {
                            "dot": self._tag("stat"),
                            "color": COLOR_DIM,
                            "tooltip": "blinks while filing · solid when the issue is open",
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
                    height=TEXT_H,
                    default_value=str(state["draft"]),
                    hint="request",
                    on_enter=True,
                    no_horizontal_scroll=True,
                    callback=self._on_submit,
                )
                self._layout.record(self._tag("chat"), TEXT_W, TEXT_H)
                layout.tooltip(
                    self._tag("chat"),
                    "request. ctrl+enter files a git issue. paste a photo to include it",
                )
                self._visual_wrap = _enable_visual_wrap(self._tag("chat"))
                self._bind_paste(self._tag("chat"))

        _LIVE[tag_prefix] = self
        dpg.set_item_user_data(parent, self.attach())
        self.render(self.state())

    # --- view -----------------------------------------------------------------

    def render(self, state: dict[str, Any]) -> None:
        """Draw the model's state: the lamp and its tip, the photo tip, and any outside edit."""
        self._lamp_now = str(state.get("lamp") or LAMP_IDLE)
        if not _DPG_LIVE:
            return
        draft = str(state.get("draft") or "")
        chat = self._tag("chat")
        if dpg.does_item_exist(chat) and draft != self._sent:
            # The draft changed outside the view (a design command, a reload).
            self._sent = draft
            dpg.set_value(chat, draft)
        model = str(state.get("model") or DEFAULT_MODEL)
        pick = self._tag("model")
        if dpg.does_item_exist(pick) and model != self._sent_model:
            self._sent_model = model
            dpg.set_value(pick, model)
        tip = str(state.get("tip") or "")
        if tip != self._drawn_tip and dpg.does_item_exist(f"{self._tag('stat_dl')}::hover::tip"):
            self._drawn_tip = tip
            self._set_tip(f"{self._tag('stat_dl')}::hover::tip", tip)
        photos = int(state.get("photos") or 0)
        if photos != self._drawn_photos and dpg.does_item_exist(f"{chat}::tip"):
            self._drawn_photos = photos
            self._refresh_photo_tip(photos)
        self._paint_lamp()

    def frame(self, dt: float) -> None:
        _ = dt
        if not self._visual_wrap:
            self._visual_wrap = _enable_visual_wrap(self._tag("chat"))
        self._apply_wrap()
        self._send_draft()
        self._send_model()
        self._paint_lamp()

    def file_issue(self) -> None:
        """FILE_ISSUE on the hosted model: what the chat shows now is what is filed."""
        self._apply_wrap()
        self._send_draft()
        self._send_model()
        self.request("FILE_ISSUE")

    def _on_submit(self, sender=None, app_data=None, user_data=None) -> None:
        _ = sender, app_data, user_data
        self.file_issue()

    # --- forwarding what the widgets hold -----------------------------------

    def _read(self) -> Optional[str]:
        """The chat's text, or ``None`` while there is no chat widget."""
        if not _DPG_LIVE:
            return None
        tag = self._tag("chat")
        if not dpg.does_item_exist(tag):
            return None
        return dpg.get_value(tag) or ""

    def _write(self, text: str) -> None:
        if not _DPG_LIVE:
            return
        tag = self._tag("chat")
        if dpg.does_item_exist(tag):
            dpg.set_value(tag, text)

    def _send_draft(self) -> None:
        text = self._read()
        if text is None or text == self._sent:
            return
        self._sent = text
        self.request("set_draft", text=text)

    def _send_model(self) -> None:
        if not _DPG_LIVE:
            return
        tag = self._tag("model")
        if not dpg.does_item_exist(tag):
            return
        choice = _chosen_model(dpg.get_value(tag) or "")
        if choice != self._sent_model:
            self._sent_model = choice
            self.request("set_model", model=choice)

    def _apply_wrap(self) -> None:
        """Break a line once it would draw past the field.

        Visual word wrap already keeps the line on screen and leaves the
        user's newlines alone. The newline fallback is only for builds that
        cannot turn that wrap on. The model is told it is a reflow, so a
        settled text stays settled.
        """
        if self._visual_wrap:
            return
        text = self._read()
        if text is None:
            return
        wrapped = _wrap(text)
        if wrapped == text:
            return
        self._send_draft()
        self._write(wrapped)
        self._sent = wrapped
        self.request("set_draft", text=wrapped, rewrap=True)

    # --- photos ------------------------------------------------------------------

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
        if int(self.state()["photos"]) >= _MAX_PHOTOS:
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
        kept = self.request(
            "add_photo", data=base64.b64encode(bytes(data)).decode("ascii"), mime=sniffed
        )
        return bool(kept)

    # --- drawing -------------------------------------------------------------------

    def _paint_lamp(self) -> None:
        if not _DPG_LIVE:
            return
        dot = self._tag("stat")
        if dpg.does_item_exist(dot):
            color = _lamp_color(self._lamp_now, time.monotonic())
            dpg.configure_item(dot, fill=color, color=color)
            dpg.set_item_user_data(dot, self._lamp_now)

    def _refresh_photo_tip(self, count: int) -> None:
        if count == 1:
            text = "1 photo. ctrl+enter files a git issue"
        elif count:
            text = f"{count} photos. ctrl+enter files a git issue"
        else:
            text = "request. ctrl+enter files a git issue. paste a photo to include it"
        self._set_tip(f"{self._tag('chat')}::tip", text)

    def _set_tip(self, tip: str, text: str) -> None:
        if not _DPG_LIVE or not dpg.does_item_exist(tip):
            return
        for child in dpg.get_item_children(tip, 1) or ():
            dpg.set_value(child, text)
            return

    def shutdown(self) -> None:
        registry = self._tag("paste")
        if _DPG_LIVE and dpg.does_item_exist(registry):
            dpg.delete_item(registry)
        _LIVE.pop(self._root_tag, None)
        super().shutdown()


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
    """What Capture saves: the draft as it reads now, the model, and the retry.

    An edit since the chat settled is a new draft. The retry belongs to the
    text it settled, not to whatever the user typed over it (the model keeps
    ``PENDING`` / ``SETTLED`` in step with ``DRAFT``).
    """
    node = _LIVE.get(tag_prefix)
    if node is None or node._read() is None:
        return {}
    node._send_draft()
    node._send_model()
    return node.hosted.parameters()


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
