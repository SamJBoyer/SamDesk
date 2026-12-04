"""Turn on word wrap for one Dear PyGui multiline field.

Dear PyGui 2.3.1 stores ImGui's word-wrap flag on the input and does not
expose it. Turning the flag on wraps long lines inside the field and leaves
the stored text alone. The offsets match Issue Builder, which uses the same
build. This module does not import Issue Builder: importing that view patches
``create_context``.

Other builds leave the flag alone. The note then shrinks the type to the
width of each line, so the text still stays inside the square.
"""

from __future__ import annotations

import ctypes
import struct
from importlib.metadata import version as _pkg_version
from pathlib import Path
from typing import Optional

_WORD_WRAP_DPG = "2.3.1"
_GCONTEXT_VADDR = 0x767868
_REGISTRY_OFFSET = 0x138
_INPUT_FLAGS_OFFSET = 0x27C
_FLAG_ON_ENTER = 0x40
_FLAG_NO_HSCROLL = 0x8000
_FLAG_WORD_WRAP = 1 << 24

_BUILD_OK: Optional[bool] = None
_SYMBOL: Optional[int] = None
_SYMBOL_READY = False
_GET_ITEM = None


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


def _resolver():
    """The Dear PyGui item lookup, resolved once. ``(None, None)`` when it is missing."""
    global _SYMBOL, _SYMBOL_READY, _GET_ITEM
    if _SYMBOL_READY:
        return _GET_ITEM, _SYMBOL
    _SYMBOL_READY = True
    symbol = _dpg_symbol(_GCONTEXT_VADDR)
    _SYMBOL = symbol
    if not symbol:
        return None, None
    try:
        import dearpygui._dearpygui as raw

        lib = ctypes.CDLL(raw.__file__)
        get_item = lib._Z7GetItemR14mvItemRegistryy
        get_item.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        get_item.restype = ctypes.c_void_p
    except Exception:
        return None, None
    _GET_ITEM = get_item
    return _GET_ITEM, _SYMBOL


def enable_word_wrap(tag: str) -> bool:
    """Wrap long lines inside ``tag`` without changing the stored text.

    Returns True when the field will wrap. Returns False when this Dear PyGui
    build does not have the flag, or the widget is not ready yet. A miss is
    safe to retry.
    """
    global _BUILD_OK
    if _BUILD_OK is False:
        return False
    import dearpygui.dearpygui as dpg

    if not dpg.does_item_exist(tag):
        return False
    if _BUILD_OK is None:
        try:
            _BUILD_OK = _pkg_version("dearpygui") == _WORD_WRAP_DPG
        except Exception:
            _BUILD_OK = False
        if not _BUILD_OK:
            return False
    get_item, symbol = _resolver()
    ctx = _read_ptr(symbol) if symbol else None
    registry = _read_ptr(ctx + _REGISTRY_OFFSET) if ctx else None
    if not registry or get_item is None:
        return False
    try:
        item = get_item(registry, int(dpg.get_alias_id(tag)))
        item_addr = int(item or 0)
        flags_addr = item_addr + _INPUT_FLAGS_OFFSET
        if not item_addr or not _readable(flags_addr, 4):
            return False
        flags = ctypes.cast(flags_addr, ctypes.POINTER(ctypes.c_uint32))
        current = int(flags.contents.value)
        if current & _FLAG_WORD_WRAP:
            return True
        expected = _FLAG_ON_ENTER | _FLAG_NO_HSCROLL
        if (current & expected) != expected or current > 0x1FFFFFF:
            return False
        flags.contents.value = current | _FLAG_WORD_WRAP
    except Exception:
        return False
    return True
