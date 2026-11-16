"""The Selkies page the browser opens is titled samdesk and has its icon."""

from __future__ import annotations

import importlib.util
import json
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "source"
DOCKERFILE = (SOURCE / "docker" / "Dockerfile").read_text(encoding="utf-8")

_SPEC = importlib.util.spec_from_file_location(
    "samdesk_brand_tab", SOURCE / "docker" / "brand_tab.py"
)
brand_tab = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(brand_tab)


def _scripts_on_path() -> None:
    scripts = str(ROOT / "tools" / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)


_INDEX = """<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <title>Selkies</title>
</head>
<body>
  <div id="app"></div>
  <script type="module" src="selkies-core.js"></script>
</body>
</html>
"""

_JS = (
    "console.warn('Selkies: could not persist');\n"
    "document.title = 'Selkies';\n"
    "fetch('manifest.json');\n"
    "document.title=\"Selkies\";\n"
    "document.title=`Selkies`,fetch(`manifest.json`);\n"
)


def test_image_brands_the_tab_after_the_web_build() -> None:
    assert "COPY docker/brand_tab.py docker/samdesk.ico /tmp/samdesk-tab/" in DOCKERFILE
    assert "python3 /tmp/samdesk-tab/brand_tab.py /opt/selkies_web" in DOCKERFILE
    assert DOCKERFILE.index("npm run build") < DOCKERFILE.index("brand_tab.py")
    assert DOCKERFILE.index("COPY --from=selkies-web /opt/selkies_web") < DOCKERFILE.index(
        "brand_tab.py"
    )


def test_committed_icon_is_the_desktop_mark(tmp_path: Path) -> None:
    _scripts_on_path()
    import install_desktop_icon  # noqa: E402

    expected = tmp_path / "samdesk.ico"
    install_desktop_icon.write_ico(expected, size=32)
    assert (SOURCE / "docker" / "samdesk.ico").read_bytes() == expected.read_bytes()


def test_brand_web_root_sets_title_icon_and_manifest(tmp_path: Path) -> None:
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text(_INDEX, encoding="utf-8")
    (web / "selkies-core.js").write_text(_JS, encoding="utf-8")
    untouched = web / "lib" / "other.js"
    untouched.parent.mkdir()
    untouched.write_text("var name = 'Selkies';\n", encoding="utf-8")

    brand_tab.brand_web_root(web)

    html = (web / "index.html").read_text(encoding="utf-8")
    assert "<title>samdesk</title>" in html
    assert "<title>Selkies</title>" not in html
    version = brand_tab.icon_version(SOURCE / "docker" / "samdesk.ico")
    assert f'rel="icon" href="favicon.ico?v={version}"' in html
    assert html.count('rel="icon"') == 1
    assert "sizes=\"32x32\"" in html
    assert html.count('id="samdesk-splash"') == 1
    assert 'aria-label="samdesk starting"' in html
    assert "status-display" in html
    assert 'classList.contains("hidden")' in html

    js = (web / "selkies-core.js").read_text(encoding="utf-8")
    assert "document.title='samdesk'" in js
    assert 'document.title="samdesk"' in js
    assert "document.title=`samdesk`" in js
    assert "console.warn('Selkies: could not persist')" in js
    assert "document.title = 'Selkies'" not in js
    assert 'document.title="Selkies"' not in js
    assert "document.title=`Selkies`" not in js
    assert untouched.read_text(encoding="utf-8") == "var name = 'Selkies';\n"

    manifest = json.loads((web / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "samdesk"
    assert manifest["short_name"] == "samdesk"
    assert manifest["icons"][0]["src"] == f"favicon.ico?v={version}"

    ico = (web / "favicon.ico").read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", ico)
    assert (reserved, kind, count) == (0, 1, 1)
    assert ico[6] == 32 and ico[7] == 32
    assert ico == (SOURCE / "docker" / "samdesk.ico").read_bytes()

    again = html
    brand_tab.brand_web_root(web)
    assert (web / "index.html").read_text(encoding="utf-8") == again
    assert (web / "selkies-core.js").read_text(encoding="utf-8") == js


def test_icon_url_changes_with_the_icon_bytes(tmp_path: Path) -> None:
    first = tmp_path / "a.ico"
    second = tmp_path / "b.ico"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    assert brand_tab.icon_version(first) == brand_tab.icon_version(first)
    assert brand_tab.icon_version(first) != brand_tab.icon_version(second)

    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text(_INDEX, encoding="utf-8")
    brand_tab.brand_web_root(web, first)
    brand_tab.brand_web_root(web, second)
    html = (web / "index.html").read_text(encoding="utf-8")
    assert html.count('rel="icon"') == 1
    assert f"favicon.ico?v={brand_tab.icon_version(second)}" in html
    assert brand_tab.icon_version(first) not in html


def test_brand_web_root_rejects_an_untitled_page(tmp_path: Path) -> None:
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<html><head></head></html>", encoding="utf-8")
    with pytest.raises(brand_tab.BrandError, match="no Selkies title"):
        brand_tab.brand_web_root(web)
