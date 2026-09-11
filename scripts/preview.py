"""Capture the Selkies stream and score whether MegaDesk fills the frame.

Run:  python scripts/preview.py
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_URL = os.environ.get("MEGADESK_PREVIEW_URL", "http://127.0.0.1:8082")
DEFAULT_PNG = ROOT / "preview" / "preview.png"
NEAR_BLACK = 8
BAR_RATIO = 0.98
ALIGN_MARGIN = 0.02
BLANK_FILL = 0.04
PNG_SIG = b"\x89PNG\r\n\x1a\n"


@dataclass
class AestheticReport:
    width: int
    height: int
    left: int = 0
    right: int = 0
    top: int = 0
    bottom: int = 0
    fill: float = 0.0
    blank: bool = False
    aligned: bool = False
    source: str = ""
    png: str = ""
    issues: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        data = asdict(self)
        data["fill"] = round(self.fill, 4)
        return data


def _chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def encode_png(width: int, height: int, rgb: bytes) -> bytes:
    expected = width * height * 3
    if len(rgb) != expected:
        raise ValueError(f"RGB buffer {len(rgb)} != {expected}")
    raw = bytearray()
    stride = width * 3
    for y in range(height):
        raw.append(0)
        raw.extend(rgb[y * stride : (y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return PNG_SIG + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + _chunk(b"IEND", b"")


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _unfilter(raw: bytes, width: int, height: int, channels: int) -> bytes:
    stride = width * channels
    out = bytearray(stride * height)
    prev = bytearray(stride)
    i = 0
    for y in range(height):
        ftype = raw[i]
        i += 1
        row = bytearray(raw[i : i + stride])
        i += stride
        if ftype == 1:
            for x in range(stride):
                left = row[x - channels] if x >= channels else 0
                row[x] = (row[x] + left) & 255
        elif ftype == 2:
            for x in range(stride):
                row[x] = (row[x] + prev[x]) & 255
        elif ftype == 3:
            for x in range(stride):
                left = row[x - channels] if x >= channels else 0
                row[x] = (row[x] + ((left + prev[x]) // 2)) & 255
        elif ftype == 4:
            for x in range(stride):
                left = row[x - channels] if x >= channels else 0
                up = prev[x]
                ul = prev[x - channels] if x >= channels else 0
                row[x] = (row[x] + _paeth(left, up, ul)) & 255
        elif ftype != 0:
            raise ValueError(f"unsupported PNG filter {ftype}")
        start = y * stride
        out[start : start + stride] = row
        prev = row
    return bytes(out)


def _drop_alpha(rgba: bytes) -> bytes:
    out = bytearray(len(rgba) // 4 * 3)
    di = 0
    for si in range(0, len(rgba), 4):
        out[di : di + 3] = rgba[si : si + 3]
        di += 3
    return bytes(out)


def _pillow_rgb(data: bytes) -> tuple[int, int, bytes]:
    import io

    from PIL import Image

    image = Image.open(io.BytesIO(data)).convert("RGB")
    return image.width, image.height, image.tobytes()


def load_rgb(data: bytes) -> tuple[int, int, bytes]:
    if data.startswith(PNG_SIG):
        return decode_png(data)
    try:
        return _pillow_rgb(data)
    except ImportError as exc:
        kind = "JPEG" if data.startswith(b"\xff\xd8") else "image"
        raise ValueError(f"not a PNG ({kind}); pip install pillow to read other screenshots") from exc


def decode_png(data: bytes) -> tuple[int, int, bytes]:
    if not data.startswith(PNG_SIG):
        raise ValueError("not a PNG")
    pos = 8
    width = height = color_type = None
    idat = bytearray()
    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        tag = data[pos + 4 : pos + 8]
        chunk = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            width, height, bit_depth, color_type, _comp, _filt, inter = struct.unpack(">IIBBBBB", chunk)
            if bit_depth != 8 or inter != 0 or color_type not in (2, 6):
                raise ValueError("unsupported PNG")
        elif tag == b"IDAT":
            idat.extend(chunk)
        elif tag == b"IEND":
            break
    if width is None or height is None or color_type is None:
        raise ValueError("PNG missing IHDR")
    channels = 3 if color_type == 2 else 4
    raw = zlib.decompress(bytes(idat))
    pixels = _unfilter(raw, width, height, channels)
    if channels == 4:
        pixels = _drop_alpha(pixels)
    return width, height, pixels


def _chan(pixel: int, mask: int) -> int:
    if mask == 0:
        return 0
    shift = (mask & -mask).bit_length() - 1
    bits = mask.bit_count()
    value = (pixel & mask) >> shift
    if bits >= 8:
        return min(255, value >> (bits - 8))
    return value * 255 // ((1 << bits) - 1)


def parse_xwd(data: bytes) -> tuple[int, int, bytes]:
    if len(data) < 100:
        raise ValueError("xwd dump is too small")
    fields = struct.unpack(">25I", data[:100])
    header_size, version, _fmt, _depth, width, height = fields[:6]
    byte_order = fields[7]
    bits_per_pixel = fields[11]
    bytes_per_line = fields[12]
    red_mask, green_mask, blue_mask = fields[14], fields[15], fields[16]
    ncolors = fields[19]
    if version != 7:
        raise ValueError(f"unsupported xwd version {version}")
    if header_size < 100 or width < 1 or height < 1:
        raise ValueError("invalid xwd header")
    pos = header_size + ncolors * 12
    pixels = data[pos:]
    nbytes = max(1, (bits_per_pixel + 7) // 8)
    rgb = bytearray(width * height * 3)
    di = 0
    for y in range(height):
        row = pixels[y * bytes_per_line : (y + 1) * bytes_per_line]
        for x in range(width):
            chunk = row[x * nbytes : x * nbytes + nbytes]
            if len(chunk) < nbytes:
                raise ValueError("truncated xwd pixel row")
            pixel = int.from_bytes(chunk, "little" if byte_order == 0 else "big")
            rgb[di] = _chan(pixel, red_mask)
            rgb[di + 1] = _chan(pixel, green_mask)
            rgb[di + 2] = _chan(pixel, blue_mask)
            di += 3
    return width, height, bytes(rgb)


def _is_black(r: int, g: int, b: int) -> bool:
    return r <= NEAR_BLACK and g <= NEAR_BLACK and b <= NEAR_BLACK


def _row_is_bar(rgb: bytes, width: int, y: int) -> bool:
    off = y * width * 3
    black = 0
    for x in range(width):
        i = off + x * 3
        if _is_black(rgb[i], rgb[i + 1], rgb[i + 2]):
            black += 1
    return black / width >= BAR_RATIO


def _col_is_bar(rgb: bytes, width: int, height: int, x: int) -> bool:
    black = 0
    for y in range(height):
        i = (y * width + x) * 3
        if _is_black(rgb[i], rgb[i + 1], rgb[i + 2]):
            black += 1
    return black / height >= BAR_RATIO


def letterbox(width: int, height: int, rgb: bytes) -> tuple[int, int, int, int]:
    top = 0
    while top < height and _row_is_bar(rgb, width, top):
        top += 1
    bottom = 0
    while bottom < height - top and _row_is_bar(rgb, width, height - 1 - bottom):
        bottom += 1
    left = 0
    while left < width and _col_is_bar(rgb, width, height, left):
        left += 1
    right = 0
    while right < width - left and _col_is_bar(rgb, width, height, width - 1 - right):
        right += 1
    return left, right, top, bottom


def score_rgb(width: int, height: int, rgb: bytes, source: str = "") -> AestheticReport:
    left, right, top, bottom = letterbox(width, height, rgb)
    inner_w = max(0, width - left - right)
    inner_h = max(0, height - top - bottom)
    fill = (inner_w * inner_h) / max(1, width * height)
    report = AestheticReport(
        width=width,
        height=height,
        left=left,
        right=right,
        top=top,
        bottom=bottom,
        fill=fill,
        blank=fill < BLANK_FILL,
        source=source,
    )
    if report.blank:
        report.issues.append("frame is blank — stream never painted")
    else:
        for name, px, total in (
            ("left", left, width),
            ("right", right, width),
            ("top", top, height),
            ("bottom", bottom, height),
        ):
            if total and px / total > ALIGN_MARGIN:
                report.issues.append(f"letterbox {name} {px}px ({px / total:.0%})")
    report.aligned = not report.issues
    return report


def score_png(data: bytes, source: str = "") -> AestheticReport:
    width, height, rgb = load_rgb(data)
    return score_rgb(width, height, rgb, source=source)


def write_preview(path: Path, width: int, height: int, rgb: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encode_png(width, height, rgb))


def grab_x11_rgb() -> tuple[int, int, bytes]:
    import ctypes
    import ctypes.util

    lib = ctypes.util.find_library("X11") or "libX11.so.6"
    x11 = ctypes.CDLL(lib)
    x11.XOpenDisplay.restype = ctypes.c_void_p
    x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x11.XDefaultRootWindow.restype = ctypes.c_ulong
    x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    x11.XGetWindowAttributes.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p]
    x11.XGetImage.restype = ctypes.POINTER(_XImage)
    x11.XGetImage.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_ulong,
        ctypes.c_int,
    ]
    x11.XDestroyImage.argtypes = [ctypes.POINTER(_XImage)]
    x11.XCloseDisplay.argtypes = [ctypes.c_void_p]

    name = os.environ.get("DISPLAY", "").encode() or None
    dpy = x11.XOpenDisplay(name)
    if not dpy:
        raise RuntimeError("cannot open X display")
    try:
        root = x11.XDefaultRootWindow(dpy)
        attrs = _XWindowAttributes()
        if x11.XGetWindowAttributes(dpy, root, ctypes.byref(attrs)) == 0:
            raise RuntimeError("XGetWindowAttributes failed")
        width, height = int(attrs.width), int(attrs.height)
        image = x11.XGetImage(dpy, root, 0, 0, width, height, 0xFFFFFFFFFFFFFFFF, 2)
        if not image:
            raise RuntimeError("XGetImage failed")
        try:
            img = image.contents
            if img.bits_per_pixel not in (24, 32) or img.width != width or img.height != height:
                raise RuntimeError(f"unexpected XImage {img.width}x{img.height}@{img.bits_per_pixel}")
            raw = ctypes.string_at(img.data, img.height * img.bytes_per_line)
            nbytes = max(1, (img.bits_per_pixel + 7) // 8)
            rgb = bytearray(width * height * 3)
            di = 0
            for y in range(height):
                row = raw[y * img.bytes_per_line : (y + 1) * img.bytes_per_line]
                for x in range(width):
                    chunk = row[x * nbytes : x * nbytes + nbytes]
                    pixel = int.from_bytes(chunk, "little" if img.byte_order == 0 else "big")
                    rgb[di] = _chan(pixel, img.red_mask)
                    rgb[di + 1] = _chan(pixel, img.green_mask)
                    rgb[di + 2] = _chan(pixel, img.blue_mask)
                    di += 3
            return width, height, bytes(rgb)
        finally:
            x11.XDestroyImage(image)
    finally:
        x11.XCloseDisplay(dpy)


class _XWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("border_width", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("visual", ctypes.c_void_p),
        ("root", ctypes.c_ulong),
        ("klass", ctypes.c_int),
        ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int),
        ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong),
        ("save_under", ctypes.c_int),
        ("colormap", ctypes.c_ulong),
        ("map_installed", ctypes.c_int),
        ("map_state", ctypes.c_int),
        ("all_event_masks", ctypes.c_long),
        ("your_event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int),
        ("screen", ctypes.c_void_p),
    ]


class _XImage(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int),
        ("data", ctypes.c_void_p),
        ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
    ]


def grab_x11_png() -> bytes:
    width, height, rgb = grab_x11_rgb()
    return encode_png(width, height, rgb)


def _xwd_dump_local() -> bytes:
    proc = subprocess.run(["xwd", "-root", "-silent"], capture_output=True, check=False)
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(detail or "xwd failed")
    return proc.stdout


def _x11_png_docker() -> bytes:
    dest = "/tmp/megadesk-preview.png"
    proc = subprocess.run(
        ["docker", "compose", "exec", "-T", "canvas", "python", "/workspace/scripts/preview.py", "--source", "x11", "--out", dest],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    if proc.returncode not in (0, 1):
        detail = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        raise RuntimeError(detail or "docker x11 capture failed")
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / "preview.png"
        copy = subprocess.run(
            ["docker", "compose", "cp", f"canvas:{dest}", str(local)],
            cwd=ROOT,
            capture_output=True,
            check=False,
        )
        if copy.returncode != 0 or not local.is_file():
            detail = (copy.stderr or proc.stderr).decode("utf-8", errors="replace").strip()
            raise RuntimeError(detail or "docker compose cp preview failed")
        return local.read_bytes()


def capture_x11() -> tuple[bytes, str]:
    if os.environ.get("DISPLAY"):
        try:
            return grab_x11_png(), "x11"
        except Exception:
            if shutil.which("xwd"):
                width, height, rgb = parse_xwd(_xwd_dump_local())
                return encode_png(width, height, rgb), "x11"
            raise
    return _x11_png_docker(), "x11-docker"


def _screenshot_stream(page) -> bytes:
    for selector in ("video", "canvas"):
        loc = page.locator(selector).first
        try:
            if loc.count() == 0:
                continue
            box = loc.bounding_box()
            if not box or box["width"] < 32 or box["height"] < 32:
                continue
            return loc.screenshot(type="png")
        except Exception:
            continue
    return page.screenshot(type="png")


def capture_browser(url: str, timeout: float = 20.0, width: int = 1920, height: int = 1080) -> tuple[bytes, str]:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("install playwright: pip install playwright && python -m playwright install chromium") from exc

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True,
            args=[
                "--autoplay-policy=no-user-gesture-required",
                "--use-angle=swiftshader",
                "--ignore-gpu-blocklist",
            ],
        )
        try:
            page = browser.new_page(viewport={"width": width, "height": height})
            page.add_init_script("window.__SELKIES_STREAMING_MODE__ = 'websockets';")
            page.goto(url, wait_until="domcontentloaded", timeout=int(timeout * 1000))
            deadline = time.time() + timeout
            best = None
            best_fill = -1.0
            while time.time() < deadline:
                png = _screenshot_stream(page)
                report = score_png(png)
                if report.fill > best_fill:
                    best = png
                    best_fill = report.fill
                if not report.blank:
                    return png, "browser"
                time.sleep(0.4)
            if best is None:
                raise RuntimeError(f"no screenshot from {url}")
            return best, "browser"
        finally:
            browser.close()


def capture(source: str = "auto", url: str = DEFAULT_URL, timeout: float = 20.0, width: int = 1920, height: int = 1080) -> tuple[bytes, str]:
    errors: list[str] = []
    if source in {"auto", "browser"}:
        try:
            return capture_browser(url, timeout=timeout, width=width, height=height)
        except Exception as exc:
            if source == "browser":
                raise
            errors.append(f"browser: {exc}")
    if source in {"auto", "x11"}:
        try:
            return capture_x11()
        except Exception as exc:
            if source == "x11":
                raise
            errors.append(f"x11: {exc}")
    raise RuntimeError("could not capture the stream\n" + "\n".join(errors))


def score_file(path: Path, source: str = "png") -> tuple[bytes, AestheticReport]:
    data = path.read_bytes()
    report = score_png(data, source=source)
    return data, report


def save_report(report: AestheticReport, png_path: Path, json_path: Path | None = None) -> Path:
    report.png = png_path.as_posix()
    json_path = json_path or png_path.with_suffix(".json")
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(report.as_dict(), indent=2) + "\n", encoding="utf-8")
    return json_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Capture the MegaDesk/Selkies stream and score layout.")
    parser.add_argument("--source", choices=("auto", "browser", "x11"), default="auto")
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--out", type=Path, default=DEFAULT_PNG)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--from-png", "--from-image", dest="from_png", type=Path)
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=1080)
    args = parser.parse_args(argv)

    try:
        if args.from_png:
            png, report = score_file(args.from_png)
            report.source = report.source or "png"
        else:
            png, source = capture(args.source, url=args.url, timeout=args.timeout, width=args.width, height=args.height)
            report = score_png(png, source=source)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_bytes(png)
        json_path = save_report(report, args.out, args.json)
    except Exception as exc:
        print(f"capture failed: {exc}", file=sys.stderr)
        return 2

    print(json.dumps(report.as_dict(), indent=2))
    print(f"wrote {args.out} and {json_path}", file=sys.stderr)
    if report.aligned:
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
