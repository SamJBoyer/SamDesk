"""The MCP server as an Engine service: one thread, one asyncio loop.

``McpService.start()`` binds the port and returns at once; ``stop()`` ends the
loop and joins the thread. Tool bodies run on worker threads
(``anyio.to_thread``), never on the loop and never on the frame thread; what
they need from Dear PyGui goes through ``Engine.call_on_frame``.

Protocol handling is the official ``mcp`` SDK: its low-level ``Server``, its
Streamable HTTP ASGI app, and its Host / Origin check
(``TransportSecuritySettings``).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import socket
import sys
import threading
import time
from typing import Any, Optional

import anyio
import mcp_types as types
import uvicorn
from jsonschema import Draft202012Validator
from mcp.server.lowlevel import Server
from mcp.server.subscriptions import InMemorySubscriptionBus, ListenHandler, ResourceUpdated
from mcp.server.transport_security import TransportSecuritySettings
from samdesk_contracts import pubsub
from samdesk_contracts.log_session import attach_log_session, session_log_path
from samdesk_contracts.secrets import RedactingFormatter, redact, redact_json

from samdesk_engine.mcp import icon, settings
from samdesk_engine.mcp.prompts import PROMPTS, render_prompt
from samdesk_engine.mcp.tools import BY_NAME, TOOLS, Tool, ToolResult, read_log
from samdesk_engine.mcp.errors import ToolError
from samdesk_engine.mcp.workspace import Workspace

log = logging.getLogger("samdesk.engine")
# The audit log: every tool call, in ``output/logs/<session>/mcp.md`` only.
audit = logging.getLogger("samdesk.mcp")

LOG_ENDPOINT = "mcp"
SERVER_NAME = "samdesk"
SERVER_VERSION = "1"
_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
_ARGS_LIMIT = 2000
START_TIMEOUT = 10.0
STOP_TIMEOUT = 6.0

URI_CATALOG = "samdesk://catalog"
URI_GRAPHS = "samdesk://graphs"
URI_GRAPH_TEMPLATE = "samdesk://graphs/{graph}"
URI_DESCRIPTION_TEMPLATE = "samdesk://graphs/{graph}/description"


def graph_uris(graph: str) -> tuple[str, str]:
    """The two resource URIs of one graph: its JSON and its plain-English description."""
    return f"{URI_GRAPHS}/{graph}", f"{URI_GRAPHS}/{graph}/description"

INSTRUCTIONS = (
    "SamDesk runs typed nodes and cables as agentic workflows (issues, task stages, "
    "coding-agent factories), one runner process per graph. These tools build, wire, run, and "
    "explain a graph by its name: every graph tool takes `graph` (the file stem; see "
    "list_graphs, open_graph, new_graph). Start with list_catalog and list_graphs. "
    "Give every node a nickname. After building: arrange, describe_graph (fix its 'Needs "
    "attention' list), save_graph; screenshot works only for the graph the canvas is showing. "
    "Tell the user before calling an action marked external or destructive. Secrets never "
    "pass through this server."
)


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


class McpService:
    """Owns the MCP thread for one Engine."""

    def __init__(self, engine: Any, *, port: Optional[int] = None, host: Optional[str] = None) -> None:
        self.engine = engine
        self.requested_port = settings.mcp_port() if port is None else int(port)
        self.host = host or settings.bind_host()
        self.port = 0
        self.workspace = Workspace(engine)
        self.state = "stopped"
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._server: Optional[uvicorn.Server] = None
        self._socket: Optional[socket.socket] = None
        self._handler: Optional[logging.Handler] = None
        self._bus = InMemorySubscriptionBus()
        self._validators: dict[str, Draft202012Validator] = {}
        self._graph_sub: Any = None
        self._touched: set[str] = set()
        self.calls = 0

    # --- lifecycle ---

    @property
    def url(self) -> str:
        """Where a client on this machine connects."""
        return f"http://127.0.0.1:{self.port}{settings.MCP_PATH}"

    def start(self) -> bool:
        """Bind and serve. False (one log line) when the port cannot be taken."""
        if self._thread is not None:
            return True
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if sys.platform == "win32":
                # Without this a second process could bind the same port.
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((self.host, self.requested_port))
            sock.listen(64)
        except OSError as exc:
            sock.close()
            self.state = "port taken"
            log.warning(
                "MCP server not started: %s:%s is not available (%s). Another SamDesk Engine "
                "probably holds it; this one runs without MCP. Set %s to use another port.",
                self.host,
                self.requested_port,
                exc,
                settings.ENV_PORT,
            )
            return False
        self._socket = sock
        self.port = int(sock.getsockname()[1])
        self._open_audit_log()
        ready = threading.Event()
        self._thread = threading.Thread(
            target=self._run, args=(ready,), name="samdesk-mcp", daemon=True
        )
        self._thread.start()
        if not ready.wait(START_TIMEOUT):
            log.warning("MCP server did not come up within %.0fs", START_TIMEOUT)
            self.stop()
            return False
        self.state = "running"
        mode = " (read-only)" if settings.read_only() else ""
        log.info("MCP server listening on %s%s", self.url, mode)
        audit.info("server started on %s%s", self.url, mode)
        return True

    def stop(self) -> None:
        """Stop serving and join the thread. Idempotent."""
        thread, self._thread = self._thread, None
        if self._graph_sub is not None:
            try:
                self._graph_sub.close()
            except Exception:
                pass
            self._graph_sub = None
        server = self._server
        if server is not None:
            server.should_exit = True
        if thread is not None and thread is not threading.current_thread():
            thread.join(STOP_TIMEOUT)
            if thread.is_alive() and server is not None:
                server.force_exit = True
                thread.join(2.0)
        if self._socket is not None:
            try:
                self._socket.close()
            except OSError:
                pass
            self._socket = None
        if self.state == "running":
            audit.info("server stopped after %d call(s)", self.calls)
            self.state = "stopped"
        self._close_audit_log()

    def attach_bus(self, bus: Any) -> None:
        """Follow ``CANVAS:GRAPH`` (the canvas changed a graph) so the graph resources of
        every graph this server has touched announce a change.
        The Engine calls this in ``boot()``, once its bus is bound."""
        self._graph_sub = bus.subscribe(
            pubsub.CANVAS_GRAPH, lambda _fields: self.graph_changed(), owner="mcp"
        )

    def graph_changed(self, graph: Optional[str] = None) -> None:
        """Tell subscribed clients the graph resources changed: ``graph``'s, or every
        graph this server has touched. Any thread."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        if graph:
            self._touched.add(graph)
        uris = [URI_GRAPHS]
        for name in [graph] if graph else sorted(self._touched):
            uris.extend(graph_uris(name))

        async def publish() -> None:
            for uri in uris:
                await self._bus.publish(ResourceUpdated(uri=uri))

        try:
            asyncio.run_coroutine_threadsafe(publish(), loop)
        except RuntimeError:
            pass

    # --- audit log ---

    def _open_audit_log(self) -> None:
        try:
            attach_log_session()
            handler = logging.FileHandler(
                session_log_path(LOG_ENDPOINT), encoding="utf-8", errors="replace"
            )
            handler.setFormatter(RedactingFormatter(_FORMAT))
            audit.addHandler(handler)
            audit.setLevel(logging.INFO)
            # Calls belong in mcp.md, not repeated in canvas.md.
            audit.propagate = False
            self._handler = handler
        except Exception:
            log.exception("Could not open the MCP audit log")

    def _close_audit_log(self) -> None:
        handler, self._handler = self._handler, None
        if handler is None:
            return
        audit.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass
        audit.propagate = True

    def _record(self, name: str, args: Any, outcome: str, started: float, detail: str) -> None:
        self.calls += 1
        try:
            shown = _json(redact_json(args))
        except Exception:
            shown = "<unprintable>"
        if len(shown) > _ARGS_LIMIT:
            shown = shown[:_ARGS_LIMIT] + "…"
        line = " ".join(str(detail).split())
        if len(line) > 300:
            line = line[:299] + "…"
        level = logging.INFO if outcome == "ok" else logging.WARNING
        audit.log(
            level,
            "call %s args=%s -> %s in %dms: %s",
            name,
            shown,
            outcome,
            int((time.monotonic() - started) * 1000),
            line,
        )

    # --- the thread ---

    def _run(self, ready: threading.Event) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            app = self._build_server().streamable_http_app(
                streamable_http_path=settings.MCP_PATH,
                host=self.host,
                transport_security=TransportSecuritySettings(
                    enable_dns_rebinding_protection=True,
                    allowed_hosts=settings.allowed_hosts(),
                    allowed_origins=settings.allowed_origins(),
                ),
            )
            config = uvicorn.Config(
                app,
                log_config=None,
                log_level="warning",
                access_log=False,
                lifespan="on",
                timeout_graceful_shutdown=2,
            )
            server = uvicorn.Server(config)
            self._server = server

            async def serve() -> None:
                task = asyncio.ensure_future(server.serve(sockets=[self._socket]))
                while not server.started and not task.done():
                    await asyncio.sleep(0.01)
                ready.set()
                await task

            loop.run_until_complete(serve())
        except Exception:
            log.exception("MCP server thread failed")
        finally:
            ready.set()
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()
            self._loop = None

    # --- protocol handlers ---

    def _build_server(self) -> Server:
        mark = icon.icon_fields()
        icons = [types.Icon(**mark)] if mark else None
        return Server(
            SERVER_NAME,
            version=SERVER_VERSION,
            title="SamDesk",
            instructions=INSTRUCTIONS,
            icons=icons,
            on_list_tools=self._list_tools,
            on_call_tool=self._call_tool,
            on_list_resources=self._list_resources,
            on_list_resource_templates=self._list_resource_templates,
            on_read_resource=self._read_resource,
            on_list_prompts=self._list_prompts,
            on_get_prompt=self._get_prompt,
            on_subscriptions_listen=ListenHandler(self._bus),
        )

    async def _list_tools(self, ctx: Any, params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(
                    name=tool.name,
                    title=tool.title,
                    description=tool.description,
                    input_schema=tool.input_schema,
                    output_schema=tool.output_schema,
                    annotations=types.ToolAnnotations(
                        title=tool.title,
                        read_only_hint=tool.read_only,
                        destructive_hint=tool.destructive,
                        open_world_hint=tool.open_world,
                    ),
                )
                for tool in TOOLS
            ]
        )

    def _check_args(self, tool: Tool, args: dict[str, Any]) -> None:
        validator = self._validators.get(tool.name)
        if validator is None:
            validator = self._validators[tool.name] = Draft202012Validator(tool.input_schema)
        problems = sorted(validator.iter_errors(args), key=lambda e: list(e.path))
        if not problems:
            return
        first = problems[0]
        where = ".".join(str(p) for p in first.path)
        properties = tool.input_schema.get("properties") or {}
        required = set(tool.input_schema.get("required") or [])
        accepted = ", ".join(
            f"{name}{'' if name in required else ' (optional)'}" for name in properties
        ) or "no arguments"
        raise ToolError(
            f"Bad arguments for {tool.name}: {(where + ': ') if where else ''}{first.message}. "
            f"It takes: {accepted}."
        )

    def _run_tool(self, tool: Tool, args: dict[str, Any]) -> tuple[ToolResult, Optional[str]]:
        """Worker thread: guard, back up, run."""
        # call_action is decided per action: a read-only action still runs.
        if settings.read_only() and not tool.read_only and tool.name != "call_action":
            raise ToolError(
                f"This server is read-only ({settings.ENV_READONLY}=1): {tool.name} changes "
                "something and is refused. Reading tools (get_graph, describe_graph, read_node, "
                "list_graphs, screenshot, get_logs) still work."
            )
        self._check_args(tool, args)
        backup = self.workspace.backup_graph(args["graph"]) if tool.changes_graph else None
        return tool.handler(self.workspace, args), backup

    async def _call_tool(self, ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        started = time.monotonic()
        name = params.name
        args = dict(params.arguments or {})
        tool = BY_NAME.get(name)
        if tool is None:
            message = f"Unknown tool {name!r}. Tools: {', '.join(t.name for t in TOOLS)}."
            self._record(name, args, "error", started, message)
            return _error(message)
        try:
            result, backup = await anyio.to_thread.run_sync(self._run_tool, tool, args)
        except ToolError as exc:
            message = redact(str(exc))
            self._record(name, args, "error", started, message)
            return _error(message)
        except Exception as exc:  # noqa: BLE001 - a tool bug must not end the session
            log.exception("MCP tool %s failed", name)
            message = redact(
                f"{name} failed inside SamDesk: {type(exc).__name__}: {exc}. "
                "Nothing else was changed by this call; get_logs node='canvas' has the traceback."
            )
            self._record(name, args, "failed", started, message)
            return _error(message)
        if backup:
            audit.info("backup %s", backup)
        summary = redact(result.summary)
        data = redact_json(result.data)
        self._record(name, args, "ok", started, summary)
        if not tool.read_only:
            narration = redact(result.narration or result.summary)
            self.engine.pubsub.publish(
                pubsub.STATUS, {"text": f"agent: {narration}", "tone": pubsub.TONE_NOTE}
            )
            if tool.changes_graph or "graph" in args:
                self.graph_changed(str(args["graph"]) if "graph" in args else None)
        content: list[Any] = [types.TextContent(type="text", text=summary)]
        for image in result.images:
            content.append(
                types.ImageContent(
                    type="image", data=base64.b64encode(image).decode("ascii"), mime_type="image/png"
                )
            )
        return types.CallToolResult(content=content, structured_content=data, is_error=False)

    # --- resources ---

    async def _list_resources(self, ctx: Any, params: Any) -> types.ListResourcesResult:
        return types.ListResourcesResult(
            resources=[
                types.Resource(
                    name="catalog",
                    title="Node catalog",
                    uri=URI_CATALOG,
                    description="Every installable node with its pins, parameters, and actions (JSON).",
                    mime_type="application/json",
                ),
                types.Resource(
                    name="graphs",
                    title="Graphs",
                    uri=URI_GRAPHS,
                    description="The graph files and which have a running runner (JSON).",
                    mime_type="application/json",
                ),
            ]
        )

    async def _list_resource_templates(self, ctx: Any, params: Any) -> types.ListResourceTemplatesResult:
        return types.ListResourceTemplatesResult(
            resource_templates=[
                types.ResourceTemplate(
                    name="graph",
                    title="A running graph",
                    uri_template=URI_GRAPH_TEMPLATE,
                    description="One running graph: members, live status, cables (JSON).",
                    mime_type="application/json",
                ),
                types.ResourceTemplate(
                    name="graph-description",
                    title="A running graph in plain English",
                    uri_template=URI_DESCRIPTION_TEMPLATE,
                    description="One running graph in plain English, with its 'Needs attention' list.",
                    mime_type="text/plain",
                ),
                types.ResourceTemplate(
                    name="node-api",
                    title="Node API.md",
                    uri_template="samdesk://nodes/{name}/api",
                    description="A node's API.md: its public calls and connections.",
                    mime_type="text/markdown",
                ),
                types.ResourceTemplate(
                    name="node-readme",
                    title="Node README.md",
                    uri_template="samdesk://nodes/{name}/readme",
                    description="A node's README.md, when it has one.",
                    mime_type="text/markdown",
                ),
                types.ResourceTemplate(
                    name="session-log",
                    title="Session log",
                    uri_template="samdesk://logs/{node}",
                    description="Tail of a current-session log: canvas, supervisor, mcp, or a back-end name.",
                    mime_type="text/plain",
                ),
            ]
        )

    def _resource(self, uri: str) -> tuple[str, str]:
        """Worker thread: ``(mime type, text)`` for ``uri``."""
        ws = self.workspace
        if uri == URI_CATALOG:
            return "application/json", _json({"nodes": list(ws.catalog().values())})
        if uri == URI_GRAPHS:
            return "application/json", _json(ws.list_graphs())
        parts = uri.split("/") if uri.startswith("samdesk://") else []
        # samdesk://graphs/{graph} -> ['samdesk:', '', 'graphs', graph]
        if len(parts) == 4 and parts[2] == "graphs" and parts[3]:
            return "application/json", _json(ws.graph(parts[3]))
        if len(parts) == 5 and parts[2] == "graphs" and parts[3] and parts[4] == "description":
            return "text/plain", ws.describe(parts[3])["text"]
        # samdesk://nodes/{name}/api -> ['samdesk:', '', 'nodes', name, 'api']
        if len(parts) == 5 and parts[2] == "nodes" and parts[4] in ("api", "readme"):
            filename = "API.md" if parts[4] == "api" else "README.md"
            return "text/markdown", ws.node_doc(parts[3], filename)
        if len(parts) == 4 and parts[2] == "logs" and parts[3]:
            tail = read_log(parts[3])
            head = "[older lines not shown]\n" if tail["truncated"] else ""
            return "text/plain", head + "\n".join(tail["lines"])
        raise ToolError(
            f"Unknown resource {uri!r}. Resources: {URI_CATALOG}, {URI_GRAPHS}, {URI_GRAPH_TEMPLATE}, "
            f"{URI_DESCRIPTION_TEMPLATE}, "
            "samdesk://nodes/{name}/api, samdesk://nodes/{name}/readme, samdesk://logs/{node}."
        )

    async def _read_resource(self, ctx: Any, params: types.ReadResourceRequestParams) -> types.ReadResourceResult:
        uri = str(params.uri)
        started = time.monotonic()
        try:
            mime, text = await anyio.to_thread.run_sync(self._resource, uri)
        except ToolError as exc:
            self._record("read_resource", {"uri": uri}, "error", started, str(exc))
            raise ValueError(redact(str(exc))) from exc
        self._record("read_resource", {"uri": uri}, "ok", started, f"{len(text)} chars")
        return types.ReadResourceResult(
            contents=[types.TextResourceContents(uri=uri, mime_type=mime, text=redact(text))]
        )

    # --- prompts ---

    async def _list_prompts(self, ctx: Any, params: Any) -> types.ListPromptsResult:
        return types.ListPromptsResult(prompts=list(PROMPTS))

    async def _get_prompt(self, ctx: Any, params: types.GetPromptRequestParams) -> types.GetPromptResult:
        return render_prompt(params.name, dict(params.arguments or {}))


def _error(message: str) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=message)], is_error=True
    )
