"""Brand the Selkies page so the browser tab reads samdesk.

The web client ships ``<title>Selkies</title>`` and no favicon, so a tab shows
a truncated Selkies name and the browser's globe. On load the websocket core
assigns ``document.title`` and, when ``manifest.json`` has a name, replaces
it. Branding covers the HTML title, that assignment (quoted with ', " or a
backtick), the manifest, and ``favicon.ico`` (the same mark as the desktop
shortcut). The icon is linked as ``favicon.ico?v=<digest>`` so a browser that
cached the earlier, icon-less page fetches it again.

The page also gets a boot splash. The stream stays black until the canvas
window exists, and once the peer is up Selkies hides its status line, so a
browser that arrives during boot looks disconnected. The splash covers that
view and leaves when the status line is hidden (connected) or shows an error.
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

# Same ink / paper / signal / muted as docker/splash.py and samdesk_contracts.chrome.
_SPLASH_REGION = re.compile(
    r"[ \t]*<!-- samdesk-splash -->.*?<!-- /samdesk-splash -->\n*",
    re.DOTALL,
)
_SPLASH_HEAD = """\
  <!-- samdesk-splash -->
  <style>
    html, body { margin: 0; background: #0A0C12; }
    #samdesk-splash {
      position: fixed;
      inset: 0;
      z-index: 20;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      background: #0A0C12;
      color: #E4E8F0;
      font-family: "DejaVu Sans", sans-serif;
      user-select: none;
    }
    #samdesk-splash .mark {
      width: 88px;
      height: 88px;
      margin-bottom: 22px;
      position: relative;
      border: 3px solid #40DCFF;
      border-radius: 18px;
      box-sizing: border-box;
    }
    #samdesk-splash .node {
      position: absolute;
      left: 18px;
      right: 18px;
      top: 22px;
      height: 26px;
      background: #10121A;
      border-top: 5px solid #40DCFF;
    }
    #samdesk-splash .pin {
      position: absolute;
      left: 50%;
      top: 48px;
      width: 4px;
      height: 16px;
      margin-left: -2px;
      background: #40DCFF;
    }
    #samdesk-splash .name {
      font-size: 64px;
      font-weight: 500;
      letter-spacing: 0.22em;
      text-indent: 0.22em;
    }
    #samdesk-splash .rule {
      width: 72px;
      height: 2px;
      margin: 16px 0 12px;
      background: #40DCFF;
    }
    #samdesk-splash .state {
      color: #8C96A8;
      font-size: 16px;
      letter-spacing: 0.38em;
      text-indent: 0.38em;
    }
  </style>
  <!-- /samdesk-splash -->
"""
_SPLASH_BODY = """\
  <!-- samdesk-splash -->
  <div id="samdesk-splash" role="status" aria-label="samdesk starting">
    <div class="mark" aria-hidden="true"><span class="node"></span><span class="pin"></span></div>
    <div class="name">samdesk</div>
    <div class="rule"></div>
    <div class="state">starting</div>
  </div>
  <script>
  (function () {
    var splash = document.getElementById("samdesk-splash");
    if (!splash) return;
    function tick() {
      var bar = document.getElementById("status-display");
      if (bar) {
        var text = bar.textContent || "";
        if (bar.classList.contains("hidden")
            || text.indexOf("Error") === 0
            || text.indexOf("cannot") !== -1
            || text.indexOf("Terminated") !== -1) {
          splash.remove();
          return;
        }
      }
      window.requestAnimationFrame(tick);
    }
    window.requestAnimationFrame(tick);
  })();
  </script>
  <!-- /samdesk-splash -->
"""


def _stamp_splash(html: str) -> str:
    """Cover the page until Selkies reports the stream connected.

    The status bar is ``#status-display``. It gains the ``hidden`` class once
    the stream is connected, which is when this plate leaves. An error line
    is left visible.
    """
    html = _SPLASH_REGION.sub("", html)
    if "</head>" not in html or "</body>" not in html:
        return html
    html = html.replace("</head>", _SPLASH_HEAD + "\n</head>", 1)
    html = html.replace("</body>", _SPLASH_BODY + "\n</body>", 1)
    return html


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
    text = _stamp_splash(text)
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
