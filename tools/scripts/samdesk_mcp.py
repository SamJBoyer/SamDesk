"""A small command-line client for the SamDesk MCP server.

For orchestrating agents whose session has no native SamDesk MCP tools (the
session started before the server was approved, or the harness has no MCP
support). It replaces hand-written shims and PowerShell JSON quoting.

SamDesk does not import this file; it is a tool.

The server is Streamable HTTP at http://127.0.0.1:8765/mcp. Override it with
``--url`` or the ``SAMDESK_MCP_URL`` environment variable.

Usage (from the repo, with the ``.venv`` that has the ``mcp`` package)::

    python tools/scripts/samdesk_mcp.py list
    python tools/scripts/samdesk_mcp.py list --json
    python tools/scripts/samdesk_mcp.py call get_graph --args '{"graph": "bug-intake"}'
    python tools/scripts/samdesk_mcp.py call describe_graph --args '{"graph": "bug-intake"}' --json

Every graph tool takes a required ``graph`` (the graph file stem). ``open_graph``
and ``new_graph`` start a runner; ``close_graph`` stops it.

Arguments for ``call`` are one JSON object, taken from the first source that
applies:

1. ``--args-file x.json``  (``--args-file -`` reads stdin)
2. ``--args '{"name": "g"}'`` inline JSON (``--args -`` reads stdin)
3. otherwise ``{}``. Stdin is never read unless you ask for it with ``-``.

PowerShell, no quoting problems: write the JSON to a file::

    Set-Content args.json '{"graph": "bug-intake", "node": "Pulse", "nickname": "tick"}'
    python tools/scripts/samdesk_mcp.py call add_node --args-file args.json

or pipe it (here-string, so quotes survive)::

    @'
    {"graph": "bug-intake", "node": "Pulse", "nickname": "tick"}
    '@ | python tools/scripts/samdesk_mcp.py call add_node --args -

Image results (screenshots) are saved to disk and the path is printed instead
of base64: ``--image-dir DIR`` (default: the current directory) names files
``<tool>-<n>.<ext>``; ``--image-out PATH`` writes the first image there.

Exit status: 0 on success; 1 when the tool result is an error or the server
cannot be reached (one line on stderr); 2 for bad usage or bad JSON.
Optional extras: ``resources`` lists resources, ``read <uri>`` reads one.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import mimetypes
import os
import sys
from pathlib import Path
from typing import Any, AsyncIterator, Optional, Sequence

DEFAULT_URL = "http://127.0.0.1:8765/mcp"


class UsageError(Exception):
    """Bad arguments: exit status 2."""


def _get(obj: Any, *names: str, default: Any = None) -> Any:
    """First attribute (or key) present, so snake_case (mcp 2) and camelCase (mcp 1) both work."""
    for name in names:
        if isinstance(obj, dict) and name in obj:
            return obj[name]
        if hasattr(obj, name):
            return getattr(obj, name)
    return default


@contextlib.asynccontextmanager
async def connect(url: str) -> AsyncIterator[Any]:
    """An initialised MCP client: the mcp 2 ``Client``, else the mcp 1 transport + session."""
    try:
        from mcp import Client
    except ImportError:
        Client = None  # noqa: N806
    if Client is not None:
        async with Client(url) as client:
            yield client
        return
    try:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
    except ImportError as exc:
        raise ConnectionError("the 'mcp' package is not installed; use the project's .venv") from exc
    async with streamablehttp_client(url) as streams:
        async with ClientSession(streams[0], streams[1]) as session:
            await session.initialize()
            yield session


def load_args(args_file: Optional[str], args_json: Optional[str], stdin: Any = None) -> dict:
    """The tool arguments as a dict; see the module docstring for the rule."""
    source, text = "no arguments", None
    if args_file is not None:
        source = "--args-file"
        text = (stdin or sys.stdin).read() if args_file == "-" else Path(args_file).read_text(encoding="utf-8-sig")
    elif args_json is not None:
        source = "--args"
        text = (stdin or sys.stdin).read() if args_json == "-" else args_json
    if text is None or not text.strip():
        return {}
    try:
        value = json.loads(text.lstrip("﻿"))
    except json.JSONDecodeError as exc:
        raise UsageError(f"{source} is not valid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise UsageError(f"{source} must be a JSON object, not {type(value).__name__}")
    return value


def _dump(model: Any) -> Any:
    if hasattr(model, "model_dump"):
        try:
            return model.model_dump(mode="json", by_alias=True, exclude_none=True)
        except TypeError:
            return model.model_dump()
    return dict(vars(model)) if hasattr(model, "__dict__") else model


def _first_line(text: Optional[str]) -> str:
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


def format_tools(tools: Sequence[Any], as_json: bool) -> str:
    if as_json:
        rows = [
            {
                "name": t.name,
                "description": _get(t, "description", default="") or "",
                "inputSchema": _get(t, "input_schema", "inputSchema", default={}),
            }
            for t in tools
        ]
        return json.dumps(rows, indent=2)
    return "\n".join(f"{t.name}: {_first_line(_get(t, 'description'))}".rstrip(": ") for t in tools)


def _extension(mime: str) -> str:
    if mime == "image/jpeg":
        return ".jpg"
    return mimetypes.guess_extension(mime) or ".img"


def save_images(tool: str, blocks: Sequence[Any], image_dir: Path, image_out: Optional[Path]) -> dict[int, Path]:
    """Write each image block to disk; the paths by block index."""
    saved: dict[int, Path] = {}
    count = 0
    for index, block in enumerate(blocks):
        if _get(block, "type") != "image":
            continue
        count += 1
        data = base64.b64decode(_get(block, "data", default=""))
        if image_out is not None and count == 1:
            path = image_out
        else:
            mime = _get(block, "mime_type", "mimeType", default="")
            path = image_dir / f"{tool}-{count}{_extension(mime)}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        saved[index] = path.resolve()
    return saved


def format_result(
    tool: str, result: Any, as_json: bool, image_dir: Path, image_out: Optional[Path]
) -> tuple[str, bool]:
    """``(text to print, is_error)`` for one tool result; images are saved first."""
    blocks = list(_get(result, "content", default=[]) or [])
    is_error = bool(_get(result, "is_error", "isError", default=False))
    saved = save_images(tool, blocks, image_dir, image_out)
    if as_json:
        content = []
        for index, block in enumerate(blocks):
            item = _dump(block)
            if index in saved:
                item = {"type": "image", "mimeType": _get(block, "mime_type", "mimeType"), "path": str(saved[index])}
            content.append(item)
        payload = {
            "content": content,
            "structuredContent": _get(result, "structured_content", "structuredContent"),
            "isError": is_error,
        }
        return json.dumps(payload, indent=2), is_error
    lines = []
    for index, block in enumerate(blocks):
        kind = _get(block, "type")
        if kind == "text":
            lines.append(_get(block, "text", default=""))
        elif kind == "image":
            lines.append(str(saved[index]))
        else:
            lines.append(json.dumps(_dump(block)))
    return "\n".join(lines), is_error


async def run(args: argparse.Namespace, out: Any, err: Any) -> int:
    arguments = load_args(args.args_file, args.args) if args.command == "call" else {}
    async with connect(args.url) as client:
        if args.command == "list":
            listed = await client.list_tools()
            print(format_tools(listed.tools, args.json), file=out)
            return 0
        if args.command == "resources":
            listed = await client.list_resources()
            for r in listed.resources:
                print(f"{r.uri}: {_first_line(_get(r, 'description', 'name'))}".rstrip(": "), file=out)
            return 0
        if args.command == "read":
            read = await client.read_resource(args.uri)
            for item in read.contents:
                print(_get(item, "text", default=json.dumps(_dump(item))), file=out)
            return 0
        result = await client.call_tool(args.tool, arguments)
        image_out = Path(args.image_out) if args.image_out else None
        text, is_error = format_result(args.tool, result, args.json, Path(args.image_dir), image_out)
        if text:
            print(text, file=out)
        if is_error:
            summary = f"{args.tool} returned isError" if args.json else _first_line(text)
            print(f"error: {args.tool} failed: {summary}", file=err)
            return 1
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="samdesk_mcp", description="Command-line client for the SamDesk MCP server.")
    parser.add_argument(
        "--url",
        default=os.environ.get("SAMDESK_MCP_URL", DEFAULT_URL),
        help=f"MCP endpoint (default {DEFAULT_URL}, or $SAMDESK_MCP_URL)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("list", help="list tools, one line each")
    p.add_argument("--json", action="store_true", help="full tool list with input schemas")
    p = sub.add_parser("call", help="call a tool")
    p.add_argument("tool")
    p.add_argument("--args-file", help="JSON object file ('-' for stdin)")
    p.add_argument("--args", help="inline JSON object ('-' for stdin)")
    p.add_argument("--json", action="store_true", help="print content, structuredContent and isError as JSON")
    p.add_argument("--image-dir", default=".", help="where image results are saved (default: current directory)")
    p.add_argument("--image-out", help="save the first image result to exactly this path")
    sub.add_parser("resources", help="list resources")
    p = sub.add_parser("read", help="read a resource")
    p.add_argument("uri")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(run(args, sys.stdout, sys.stderr))
    except UsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: cannot read arguments or write output: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, FileNotFoundError) else 1
    except Exception as exc:  # noqa: BLE001 - one line, non-zero, never a traceback
        while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
            exc = exc.exceptions[0]
        line = f"error: cannot use {args.url}: {type(exc).__name__}: {exc}".splitlines()[0]
        print(line, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
