"""The Selkies page opens a finished pull request. The operator image has no browser."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_PATH = (
    ROOT
    / "source/nodes/CursorCloudFactory/cloud_factory_frontend/open_pull.py"
)
_SPEC = importlib.util.spec_from_file_location("samdesk_open_pull", _PATH)
open_pull = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(open_pull)

_PAGE = "<html><head><title>samdesk</title></head><body><div id=\"app\"></div></body></html>"
_PULL = "https://github.com/acme/widgets/pull/3"


def test_hook_is_added_once_and_only_accepts_a_plain_http_link() -> None:
    script = open_pull.hook_markup()
    assert f'id="{open_pull.HOOK_ID}"' in script
    assert '"samdesk-open.txt"' in script
    assert 'parsed.protocol !== "http:"' in script
    assert 'parsed.protocol !== "https:"' in script
    assert "parsed.username || parsed.password" in script
    assert 'window.open(url, "_blank")' in script
    assert "pending.close" in script

    first = open_pull.inject_open_hook(_PAGE)
    assert first.count(open_pull.HOOK_ID) == 1
    assert first.index(open_pull.HOOK_ID) < first.index("</body>")
    assert open_pull.inject_open_hook(first) == first

    bare = open_pull.inject_open_hook("<html><head></head></html>")
    assert bare.count(open_pull.HOOK_ID) == 1


def test_install_and_signal_file_round_trip(tmp_path: Path) -> None:
    index = tmp_path / "index.html"
    index.write_text(_PAGE, encoding="utf-8")
    assert open_pull.install_open_hook(tmp_path) == "added"
    assert open_pull.install_open_hook(tmp_path) == "present"
    text = index.read_text(encoding="utf-8")
    assert text.count(open_pull.HOOK_ID) == 1
    assert not (tmp_path / ".index.html.tmp").exists()

    open_pull.write_open_signal(tmp_path, _PULL, 4, _PULL, 1_700_000_000_000)
    lines = (tmp_path / open_pull.OPEN_FILE).read_text(encoding="utf-8").splitlines()
    assert lines == [_PULL, "4", _PULL, "1700000000000"]
    assert not (tmp_path / f".{open_pull.OPEN_FILE}.tmp").exists()

    folded = open_pull.format_open_signal("https://example.com/a\nb", 2, "https://example.com/c", 9)
    assert folded.splitlines()[0] == "https://example.com/ab"
    assert open_pull.install_open_hook(tmp_path / "missing") == "missing"


def _reset_launcher(fe) -> None:
    fe._HOOK_READY = False
    fe._HOOK_FRESH = False
    fe._SIGNAL_OK = True
    fe._ARMED_URL = ""
    fe._ARMED_BY = ""
    fe._CLICK_SEQ = 0
    fe._CLICK_URL = ""
    fe._CLICK_STAMP = 0


def test_a_press_publishes_the_pull_instead_of_the_system_browser(
    tmp_path: Path, monkeypatch
) -> None:
    """The page file is the opener. webbrowser stays closed when the page is there."""
    index = tmp_path / "index.html"
    index.write_text(_PAGE, encoding="utf-8")
    monkeypatch.setenv("SAMDESK_OPEN_ROOT", str(tmp_path))
    from cloud_factory_frontend import app as fe

    calls: list[object] = []
    monkeypatch.setattr(fe.webbrowser, "open", lambda *args, **kwargs: calls.append(args))
    _reset_launcher(fe)
    try:
        fe._launch_browser(_PULL)
        fe._launch_browser("javascript:alert(1)")
        fe._launch_browser("https://user:tok@github.com/acme/widgets/pull/1")
        lines = (tmp_path / "samdesk-open.txt").read_text(encoding="utf-8").splitlines()
        assert lines[1] == "1"
        assert lines[2] == _PULL
        assert calls == []
        assert open_pull.HOOK_ID in index.read_text(encoding="utf-8")
        assert fe._HOOK_FRESH is True

        fe._launch_browser("https://github.com/acme/widgets/pull/8")
        again = (tmp_path / "samdesk-open.txt").read_text(encoding="utf-8").splitlines()
        assert again[1] == "2"
        assert again[2] == "https://github.com/acme/widgets/pull/8"

        fe._set_armed_pull("board-a", _PULL)
        fe._set_armed_pull("board-b", "")
        held = (tmp_path / "samdesk-open.txt").read_text(encoding="utf-8").splitlines()
        assert held[0] == _PULL
        fe._set_armed_pull("board-a", "")
        cleared = (tmp_path / "samdesk-open.txt").read_text(encoding="utf-8").splitlines()
        assert cleared[0] == ""
        assert calls == []
    finally:
        _reset_launcher(fe)
