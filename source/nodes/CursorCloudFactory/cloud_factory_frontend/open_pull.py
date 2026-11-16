"""Tell the Selkies page to open a pull request.

The operator image has no browser. The page under ``SELKIES_WEB_ROOT`` is the
browser the operator is looking at. ``install_open_hook`` adds one script to
``index.html``. ``write_open_signal`` writes ``samdesk-open.txt`` next to it:

    hover url
    click sequence
    click url
    click time in milliseconds

The script opens the hover url on the next primary press, so the new tab is
part of that press, then keeps that tab only when the press was a successful
run. A press that lands before the hover is known opens the click url while
that press is still the current gesture. Anything that is not http(s), or
that carries credentials, stays closed.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

OPEN_FILE = "samdesk-open.txt"
HOOK_ID = "samdesk-open-hook"

_HOOK = """<script id="__HOOK_ID__">
(function () {
  var fileName = __FILE_NAME__;
  var pollMs = 50;
  var gestureMs = 1200;
  var freshMs = 1500;
  var seen = "";
  var armed = "";
  var gestureUntil = 0;
  var pending = null;
  var pendingUrl = "";
  var waitTimer = 0;
  function allow(raw) {
    var text = String(raw || "").replace(/^\\s+|\\s+$/g, "");
    if (!text) return "";
    var parsed;
    try { parsed = new URL(text); }
    catch (err) { return ""; }
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return "";
    if (parsed.username || parsed.password || !parsed.host) return "";
    return parsed.href;
  }
  function finish(url) {
    if (waitTimer) { window.clearTimeout(waitTimer); waitTimer = 0; }
    if (!url) {
      if (pending) { try { pending.close(); } catch (err) {} }
    } else if (pending && url !== pendingUrl) {
      try { pending.location.href = url; }
      catch (err) {}
    } else if (!pending) {
      var opened = window.open(url, "_blank");
      if (opened) { try { opened.opener = null; } catch (err) {} }
    }
    if (pending) { try { pending.opener = null; } catch (err) {} }
    pending = null;
    pendingUrl = "";
  }
  document.addEventListener("pointerdown", function (event) {
    if (!event || event.button !== 0) return;
    gestureUntil = Date.now() + gestureMs;
    if (waitTimer) { window.clearTimeout(waitTimer); waitTimer = 0; }
    if (!armed) { pending = null; pendingUrl = ""; return; }
    pending = window.open(armed, "_blank");
    pendingUrl = armed;
    if (pending) { try { pending.opener = null; } catch (err) {} }
    waitTimer = window.setTimeout(function () {
      waitTimer = 0;
      if (!pending) return;
      try { pending.close(); } catch (err) {}
      pending = null;
      pendingUrl = "";
    }, gestureMs);
  }, true);
  function tick() {
    var target;
    try { target = new URL(fileName, window.location.href); }
    catch (err) { return; }
    target.searchParams.set("t", String(Date.now()));
    fetch(target.href, {cache: "no-store", credentials: "same-origin"})
      .then(function (response) { return response.ok ? response.text() : ""; })
      .then(function (text) {
        var lines = String(text || "").split("\\n");
        armed = allow(lines[0]);
        var seq = String(lines[1] || "").replace(/^\\s+|\\s+$/g, "");
        var click = allow(lines[2]);
        var stamp = Number(lines[3] || 0);
        var fresh = stamp && Math.abs(Date.now() - stamp) < freshMs;
        if (!seq || seq === "0" || seq === seen || !fresh) return;
        if (!(Date.now() < gestureUntil || pending)) { seen = seq; return; }
        seen = seq;
        finish(click);
      })
      .catch(function () {});
  }
  window.setInterval(tick, pollMs);
})();
</script>
"""


def hook_markup() -> str:
    """The script tag inserted into the Selkies page."""
    return (
        _HOOK.replace("__HOOK_ID__", HOOK_ID).replace(
            "__FILE_NAME__", json.dumps(OPEN_FILE)
        )
    )


def inject_open_hook(html: str) -> str:
    """Return ``html`` with the opener script. A page that already has it is unchanged."""
    if HOOK_ID in html:
        return html
    script = hook_markup()
    if "</body>" in html:
        return html.replace("</body>", script + "</body>", 1)
    return html + script


def install_open_hook(root: Path) -> str:
    """Write the opener into ``root/index.html``.

    ``added`` when this call inserted it, ``present`` when it was already
    there, ``missing`` when there is no page to edit.
    """
    index = Path(root) / "index.html"
    if not index.is_file():
        return "missing"
    text = index.read_text(encoding="utf-8")
    updated = inject_open_hook(text)
    if updated == text:
        return "present" if HOOK_ID in text else "missing"
    temporary = index.with_name(".index.html.tmp")
    temporary.write_text(updated, encoding="utf-8")
    os.replace(temporary, index)
    return "added"


def format_open_signal(hover: str, seq: int, click: str, stamp_ms: int) -> str:
    """Four lines the page script reads. Newlines in a url are dropped."""

    def one_line(value: str) -> str:
        return str(value or "").replace("\r", "").replace("\n", "").strip()

    return f"{one_line(hover)}\n{int(seq)}\n{one_line(click)}\n{int(stamp_ms)}\n"


def write_open_signal(
    root: Path, hover: str, seq: int, click: str, stamp_ms: int
) -> None:
    """Replace ``samdesk-open.txt`` in one step so a poll never reads a half write."""
    path = Path(root) / OPEN_FILE
    temporary = path.with_name(f".{OPEN_FILE}.tmp")
    temporary.write_text(
        format_open_signal(hover, seq, click, stamp_ms), encoding="utf-8"
    )
    os.replace(temporary, path)
