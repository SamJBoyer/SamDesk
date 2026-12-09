"""tools/scripts/samdesk_mcp.py: argument rules, result formatting, and a real server."""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "scripts" / "samdesk_mcp.py"
_spec = importlib.util.spec_from_file_location("samdesk_mcp_script", SCRIPT)
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

PNG = b"\x89PNG\r\n\x1a\nfake"


def _result(*blocks, structured=None, is_error=False):
    return SimpleNamespace(content=list(blocks), structured_content=structured, is_error=is_error)


def _text(value):
    return SimpleNamespace(type="text", text=value)


def _image(data=PNG):
    return SimpleNamespace(type="image", data=base64.b64encode(data).decode(), mime_type="image/png")


def test_load_args_rules(tmp_path) -> None:
    assert cli.load_args(None, None) == {}
    assert cli.load_args(None, '{"a": 1}') == {"a": 1}
    path = tmp_path / "a.json"
    path.write_text('﻿{"b": 2}', encoding="utf-8")  # PowerShell 5 writes a BOM
    assert cli.load_args(str(path), None) == {"b": 2}
    assert cli.load_args("-", None, io.StringIO('{"c": 3}')) == {"c": 3}
    assert cli.load_args(None, "-", io.StringIO('{"d": 4}')) == {"d": 4}
    with pytest.raises(cli.UsageError):
        cli.load_args(None, "[1]")
    with pytest.raises(cli.UsageError):
        cli.load_args(None, "{nope")


def test_format_result_saves_images_and_reports_errors(tmp_path) -> None:
    result = _result(_text("hello"), _image(), structured={"k": 1})
    text, is_error = cli.format_result("shot", result, False, tmp_path, None)
    path = tmp_path / "shot-1.png"
    assert path.read_bytes() == PNG and not is_error
    assert text.splitlines() == ["hello", str(path.resolve())]
    assert base64.b64encode(PNG).decode() not in text

    out = tmp_path / "sub" / "one.png"
    text, _ = cli.format_result("shot", result, True, tmp_path, out)
    payload = json.loads(text)
    assert out.read_bytes() == PNG
    assert payload["structuredContent"] == {"k": 1} and payload["isError"] is False
    assert payload["content"][1]["path"] == str(out.resolve())

    _, is_error = cli.format_result("t", _result(_text("boom"), is_error=True), False, tmp_path, None)
    assert is_error


class FakeClient:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def call_tool(self, tool, arguments):
        self.calls.append((tool, arguments))
        return self.result


def _run(monkeypatch, argv, result):
    fake = FakeClient(result)
    monkeypatch.setattr(cli, "connect", lambda url: fake)
    out, err = io.StringIO(), io.StringIO()
    args = cli.build_parser().parse_args(argv)
    return cli.asyncio.run(cli.run(args, out, err)), out.getvalue(), err.getvalue(), fake


def test_call_exit_codes(monkeypatch) -> None:
    code, out, err, fake = _run(monkeypatch, ["call", "t", "--args", '{"x": 1}'], _result(_text("fine")))
    assert (code, out, err) == (0, "fine\n", "") and fake.calls == [("t", {"x": 1})]
    code, out, err, _ = _run(monkeypatch, ["call", "t"], _result(_text("no such node"), is_error=True))
    assert code == 1 and err == "error: t failed: no such node\n"


def test_unreachable_server_is_one_line_and_nonzero(capsys) -> None:
    assert cli.main(["--url", "http://127.0.0.1:9/mcp", "list"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("error: ") and len(err.strip().splitlines()) == 1


def test_bad_json_exits_2(capsys) -> None:
    assert cli.main(["call", "t", "--args", "{nope"]) == 2
    assert "not valid JSON" in capsys.readouterr().err


@pytest.mark.canvas
def test_against_a_real_server(mcp_harness, tmp_path) -> None:
    """The script runs as a process while the test thread keeps the frame loop turning."""
    url = mcp_harness.engine.mcp.url

    def script(*argv, stdin=None):
        proc = subprocess.Popen(
            [sys.executable, str(SCRIPT), "--url", url, *argv],
            stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=tmp_path,
        )
        if stdin:
            proc.stdin.write(stdin)
            proc.stdin.close()
        deadline = time.monotonic() + 60
        while proc.poll() is None:
            assert time.monotonic() < deadline, "script timed out"
            mcp_harness.pump(1)
        return proc.returncode, proc.stdout.read(), proc.stderr.read()

    code, out, err = script("list")
    assert code == 0, err
    assert any(line.startswith("get_graph: ") for line in out.splitlines())
    code, out, err = script("list", "--json")
    tools = {t["name"]: t for t in json.loads(out)}
    assert tools["get_graph"]["inputSchema"] and tools["get_graph"]["description"]

    code, out, err = script("call", "get_graph", "--args", '{"graph": "graph"}', "--json")
    assert code == 0, err
    assert json.loads(out)["structuredContent"]["members"] == []

    (tmp_path / "a.json").write_text('{"graph": "graph", "node": "Nope", "nickname": "x"}')
    code, out, err = script("call", "add_node", "--args-file", "a.json")
    assert code == 1 and err.startswith("error: add_node failed")
    code, out, err = script("call", "get_graph", "--args", "-", stdin='{"graph": "graph"}')
    assert code == 0, err

    code, out, err = script("call", "screenshot", "--args", '{"graph": "graph", "target": "viewport"}', "--image-out", str(tmp_path / "s.png"))
    assert code == 0, err
    assert (tmp_path / "s.png").read_bytes().startswith(b"\x89PNG")
