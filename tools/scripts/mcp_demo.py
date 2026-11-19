"""Build a small labelled workflow on a running SamDesk through its MCP server.

    python tools/scripts/up.py
    .venv/Scripts/python tools/scripts/mcp_demo.py

Connects with the official SDK client to http://127.0.0.1:8765/mcp, creates
the graph ``mcp-demo``, and builds:

    Pulse ─when→ TicketDispatcher ─work_order→ WorkStage ─task→ CursorCloudFactory
    GhAccessNode ─repo→ TicketDispatcher      Model ─model→ WorkStage

then runs ``arrange``, prints ``describe_graph``, saves ``screenshot`` to
``output/mcp/demo.png``, saves the graph, and reopens the graph that was open
before. It is a dry graph: the timer is not armed, no repo is set unless
``--repo`` is given, and no action is called at all, so nothing reaches GitHub
or Cursor. Watch http://127.0.0.1:8082 while it runs.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_URL = "http://127.0.0.1:8765/mcp"
DEFAULT_OUT = ROOT / "output" / "mcp" / "demo.png"
GRAPH = "mcp-demo"


class DemoError(RuntimeError):
    pass


def _text(result) -> str:
    return "\n".join(c.text for c in result.content if getattr(c, "type", "") == "text")


async def run(url: str, out: Path, repo: str, pause: float, keep_open: bool) -> int:
    from mcp import Client

    async with Client(url) as client:

        async def call(tool: str, **args) -> dict:
            result = await client.call_tool(tool, args)
            if result.is_error:
                raise DemoError(f"{tool}: {_text(result)}")
            print(f"  {tool}: {_text(result).splitlines()[0]}")
            if pause:
                await asyncio.sleep(pause)
            return result.structured_content

        tools = await client.list_tools()
        print(f"connected to {url} ({len(tools.tools)} tools)")
        before = await call("get_graph")
        previous = before["name"]
        if before["dirty"] and previous != GRAPH:
            raise DemoError(
                f"the open graph '{previous}' has unsaved changes "
                f"({'; '.join(before['unsaved_changes'][:3])}). Save it on the canvas first."
            )

        existing = {g["name"] for g in (await call("list_graphs"))["graphs"]}
        if GRAPH in existing:
            if previous != GRAPH:
                await call("open_graph", name=GRAPH)
            for member in (await call("get_graph"))["members"]:
                await call("remove_node", member_id=member["member_id"])
        else:
            await call("new_graph", name=GRAPH)

        catalog = {node["name"] for node in (await call("list_catalog"))["nodes"]}
        wanted = {"Pulse", "GhAccessNode", "TicketDispatcher", "Model", "WorkStage", "CursorCloudFactory"}
        if not wanted <= catalog:
            raise DemoError(f"the catalog is missing {sorted(wanted - catalog)}")

        async def add(node: str, nickname: str, **parameters) -> str:
            args = {"node": node, "nickname": nickname}
            if parameters:
                args["parameters"] = parameters
            return (await call("add_node", **args))["member_id"]

        async def cable(src: str, src_pin: str, dst: str, dst_pin: str) -> None:
            await call("connect", src_member_id=src, src_pin=src_pin, dst_member_id=dst, dst_pin=dst_pin)

        repo_parameters = {"GIT_URL": repo} if repo else {}
        source = await add("GhAccessNode", "Repo", **repo_parameters)
        tick = await add("Pulse", "Every minute", TIMER_SEC="60", TIMER_ON="0")
        intake = await add("TicketDispatcher", "Bug intake", ISSUE_LABEL="agent-ready")
        coder = await add("Model", "Coder")
        stage = await add("WorkStage", "Stage")
        factory = await add("CursorCloudFactory", "Cloud agents")
        await cable(tick, "when", intake, "when")
        await cable(source, "repo", intake, "repo")
        await cable(intake, "work_order", stage, "work_order")
        await cable(coder, "model", stage, "model")
        await cable(stage, "task", factory, "task")

        await call("arrange")
        described = await call("describe_graph")
        print()
        print(described["text"])
        print()

        shot = await client.call_tool("screenshot", {"target": "graph"})
        if shot.is_error:
            raise DemoError(f"screenshot: {_text(shot)}")
        image = next(c for c in shot.content if getattr(c, "type", "") == "image")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(base64.b64decode(image.data))
        info = shot.structured_content
        print(f"  screenshot: {info['width']}x{info['height']} -> {out}")

        await call("save_graph")
        if not keep_open and previous != GRAPH:
            await call("open_graph", name=previous)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", default=DEFAULT_URL, help=f"MCP endpoint (default {DEFAULT_URL})")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="where the screenshot is written")
    parser.add_argument("--repo", default="", help="a GitHub repo URL for the Repo node (default: none)")
    parser.add_argument("--pause", type=float, default=0.4, help="seconds between steps, so a person can watch")
    parser.add_argument("--keep-open", action="store_true", help=f"leave '{GRAPH}' open instead of reopening the previous graph")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(run(args.url, args.out, args.repo, args.pause, args.keep_open))
    except DemoError as exc:
        print(f"mcp_demo: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - a connection failure is the usual case
        detail = str(exc) or type(exc).__name__
        print(
            f"mcp_demo: could not talk to {args.url}: {detail}\n"
            "Is SamDesk running (python tools/scripts/up.py) with MCP on (SAMDESK_MCP is not 0)?",
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
