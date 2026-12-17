"""Build a small labelled workflow on a running SamDesk through its MCP server.

    python tools/scripts/up.py
    .venv/Scripts/python tools/scripts/mcp_demo.py

Connects with the official SDK client to http://127.0.0.1:8765/mcp, creates
the graph ``mcp-demo``, and builds the composed path:

    GhAccessNode ─repo→ BranchSelector ─target→ CursorSkill ─command→ WorkOrderStage
    GhAccessNode ─repo→ CursorSkill
    GhAccessNode ─repo→ WorkOrderStage
    BranchSelector ─target→ WorkOrderStage
    BranchSelector ─when→ WorkOrderStage   (Work Stage sends only on WHEN)
    BranchSelector ─when→ TaskStage
    WorkOrderStage ─work_order→ TaskStage ←model─ Model
    TaskStage ─task→ CursorCloudFactory

Issue Selector in WORK_ORDER mode can still cable straight into Task Stage
with WHEN left open. That direct path is not this graph.

Every tool names the graph it acts on (``graph="mcp-demo"``); the runner of
that graph does the work. Then it runs ``arrange``, prints ``describe_graph``,
saves ``screenshot`` to ``output/mcp/demo.png`` when the canvas is showing
``mcp-demo`` (view it from Supervisor > graphs; MCP never switches the canvas
view, so otherwise the screenshot is skipped), and saves the graph. It is a
dry graph: no repo is set unless ``--repo`` is given, and no action is called
at all, so nothing reaches GitHub or Cursor. Watch http://127.0.0.1:8082 while
it runs. ``--close`` stops the graph's runner at the end.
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


async def run(url: str, out: Path, repo: str, pause: float, close: bool) -> int:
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
        listed = {g["name"]: g for g in (await call("list_graphs"))["graphs"]}
        if GRAPH not in listed:
            await call("new_graph", graph=GRAPH)
        else:
            if not listed[GRAPH]["running"]:
                await call("open_graph", graph=GRAPH)
            for member in (await call("get_graph", graph=GRAPH))["members"]:
                await call("remove_node", graph=GRAPH, member_id=member["member_id"])

        catalog = {node["name"] for node in (await call("list_catalog"))["nodes"]}
        wanted = {
            "GhAccessNode",
            "BranchSelector",
            "CursorSkill",
            "WorkOrderStage",
            "Model",
            "TaskStage",
            "CursorCloudFactory",
        }
        if not wanted <= catalog:
            raise DemoError(f"the catalog is missing {sorted(wanted - catalog)}")

        async def add(node: str, nickname: str, **parameters) -> str:
            args = {"graph": GRAPH, "node": node, "nickname": nickname}
            if parameters:
                args["parameters"] = parameters
            return (await call("add_node", **args))["member_id"]

        async def cable(src: str, src_pin: str, dst: str, dst_pin: str) -> None:
            await call(
                "connect", graph=GRAPH, src_member_id=src, src_pin=src_pin, dst_member_id=dst, dst_pin=dst_pin
            )

        repo_parameters = {"GIT_URL": repo} if repo else {}
        output = await add("GhAccessNode", "Repo", **repo_parameters)
        branch = await add("BranchSelector", "Branch")
        skill = await add("CursorSkill", "Skill")
        order = await add("WorkOrderStage", "Order")
        coder = await add("Model", "Coder")
        stage = await add("TaskStage", "Stage")
        factory = await add("CursorCloudFactory", "Cloud agents")
        await cable(output, "repo", branch, "repo")
        await cable(output, "repo", skill, "repo")
        await cable(output, "repo", order, "repo")
        await cable(branch, "target", skill, "target")
        await cable(branch, "target", order, "target")
        await cable(skill, "command", order, "command")
        await cable(order, "work_order", stage, "work_order")
        await cable(branch, "when", order, "when")
        await cable(branch, "when", stage, "when")
        await cable(coder, "model", stage, "model")
        await cable(stage, "task", factory, "task")

        await call("arrange", graph=GRAPH)
        described = await call("describe_graph", graph=GRAPH)
        print()
        print(described["text"])
        print()

        shot = await client.call_tool("screenshot", {"graph": GRAPH, "target": "graph"})
        if shot.is_error:
            print(f"  screenshot skipped: {_text(shot)}")
        else:
            image = next(c for c in shot.content if getattr(c, "type", "") == "image")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(base64.b64decode(image.data))
            info = shot.structured_content
            print(f"  screenshot: {info['width']}x{info['height']} -> {out}")

        await call("save_graph", graph=GRAPH)
        if close:
            await call("close_graph", graph=GRAPH)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", default=DEFAULT_URL, help=f"MCP endpoint (default {DEFAULT_URL})")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="where the screenshot is written")
    parser.add_argument("--repo", default="", help="a GitHub repo URL for the Repo node (default: none)")
    parser.add_argument("--pause", type=float, default=0.4, help="seconds between steps, so a person can watch")
    parser.add_argument("--close", action="store_true", help=f"stop the runner of '{GRAPH}' at the end")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(run(args.url, args.out, args.repo, args.pause, args.close))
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
