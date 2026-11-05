"""Brand the Selkies page so the browser tab reads samdesk.

The web client ships ``<title>Selkies</title>`` and no favicon, so a tab shows
a truncated Selkies name and the browser's globe. On load the websocket core
assigns ``document.title`` and, when ``manifest.json`` has a name, replaces
it. Branding covers the HTML title, that assignment (quoted with ', " or a
backtick), the manifest, and ``favicon.ico`` (the same mark as the desktop
shortcut). The icon is linked as ``favicon.ico?v=<digest>`` so a browser that
cached the earlier, icon-less page fetches it again.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ICON = HERE / "samdesk.ico"
TAB_NAME = "samdesk"

_TITLE = re.compile(r"<title>\s*Selkies\s*</title>")
_JS_TITLE = re.compile(rb"""document\.title\s*=\s*(['"`])Selkies\1""")
_OLD_LINK = re.compile(r'\s*<link rel="icon"[^>]*>')
_LINK = (
    '<link rel="icon" href="favicon.ico?v={version}" type="image/x-icon" '
    'sizes="32x32">'
)
_MANIFEST = (
    '{{"name":"samdesk","short_name":"samdesk",'
    '"icons":[{{"src":"favicon.ico?v={version}","sizes":"32x32",'
    '"type":"image/x-icon"}}],'
    '"start_url":".","display":"standalone",'
    '"background_color":"#0A0C12","theme_color":"#0A0C12"}}\n'
)


def icon_version(icon: Path) -> str:
    """Short digest of the icon bytes.

    Browsers keep favicons in their own store, apart from the HTTP cache, and
    reuse a remembered "no icon" or old icon for an unchanged URL. A URL that
    changes with the bytes makes every browser fetch the current mark.
    """
    return hashlib.sha256(Path(icon).read_bytes()).hexdigest()[:10]


class BrandError(RuntimeError):
    pass


def brand_web_root(root: Path, icon: Path | None = None) -> None:
    """Stamp the tab name and icon onto a built Selkies web root."""
    web = Path(root)
    mark = Path(icon) if icon is not None else ICON
    index = web / "index.html"
    if not index.is_file():
        raise BrandError(f"missing {index}")
    if not mark.is_file():
        raise BrandError(f"missing {mark}")

    text = index.read_text(encoding="utf-8")
    if "<title>samdesk</title>" not in text:
        updated, count = _TITLE.subn("<title>samdesk</title>", text, count=1)
        if count != 1:
            raise BrandError("index.html has no Selkies title")
        text = updated
    version = icon_version(mark)
    text = _OLD_LINK.sub("", text)
    text = text.replace(
        "<title>samdesk</title>",
        "<title>samdesk</title>\n  " + _LINK.format(version=version),
        1,
    )
    index.write_text(text, encoding="utf-8")

    shutil.copyfile(mark, web / "favicon.ico")
    (web / "manifest.json").write_text(
        _MANIFEST.format(version=version), encoding="utf-8"
    )

    for js in web.rglob("*.js"):
        raw = js.read_bytes()
        patched = _JS_TITLE.sub(
            lambda match: b"document.title="
            + match.group(1)
            + b"samdesk"
            + match.group(1),
            raw,
        )
        if patched != raw:
            js.write_bytes(patched)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("usage: brand_tab.py WEB_ROOT", file=sys.stderr)
        return 2
    try:
        brand_web_root(Path(args[0]))
    except BrandError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
