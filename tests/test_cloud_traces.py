"""Agent-run traces: one JSONL per cloud agent, filed by graph and issue.

The session log keeps its short lines. These tests pin what only the trace
has: whole thinking and assistant blocks, and tool args / results.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from samdesk_contracts.trace import (
    TraceFile,
    find_trace,
    trace_path,
    traces_root,
)


def _records(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_trace_path_is_filed_by_graph_then_issue(tmp_path: Path) -> None:
    path = trace_path(agent_id="bc-abc123", graph="mega_cloud.json", issue="#228")
    assert path == traces_root() / "mega_cloud" / "issue-228" / "bc-abc123.jsonl"
    root = (tmp_path / "output").resolve()
    assert path.is_relative_to(root)
    assert path.relative_to(root).parts[0] == "Traces"
    bare = trace_path(agent_id="bc-abc123")
    assert bare.parent.parent.name == "no-graph"
    assert bare.parent.name == "no-issue"


def test_reopen_by_agent_id_appends_to_the_launch_file(redis_down) -> None:
    first = TraceFile.open("bc-reopen1", graph="default", issue="7")
    first.write("run", run_id="run-1")
    assert find_trace("bc-reopen1") == first.path

    again = TraceFile.open("bc-reopen1")
    assert again.path == first.path
    again.write("reattach", run_id="run-1")
    kinds = [record["kind"] for record in _records(first.path)]
    assert kinds == ["run", "reattach"]


def test_trace_keeps_whole_blocks_and_tool_payloads(redis_down) -> None:
    """The shapes ``cursor_sdk`` 1.0.32 yields, split the way a stream splits them."""
    pytest.importorskip("cursor_sdk")
    from cursor_sdk.types import (
        SDKAssistantMessage,
        SDKAssistantMessageContent,
        SDKThinkingMessage,
        SDKToolUseMessage,
        TextBlock,
    )

    from CloudFactoryManager.transcript import Transcript

    def assistant(text: str) -> SDKAssistantMessage:
        return SDKAssistantMessage(
            type="assistant",
            agent_id="bc-trace01",
            run_id="run-1",
            message=SDKAssistantMessageContent(content=(TextBlock(type="text", text=text),)),
        )

    def thinking(text: str, ms=None) -> SDKThinkingMessage:
        return SDKThinkingMessage(
            type="thinking",
            agent_id="bc-trace01",
            run_id="run-1",
            text=text,
            thinking_duration_ms=ms,
        )

    stream = [
        thinking("First I "),
        thinking("read the file.", 42),
        SDKToolUseMessage(
            type="tool_call",
            agent_id="bc-trace01",
            run_id="run-1",
            call_id="call-1",
            name="Shell",
            status="completed",
            args={"command": "ls"},
            result={"stdout": "README.md"},
        ),
        assistant("Done "),
        assistant("reading."),
    ]

    async def events():
        for message in stream:
            yield message

    trace = TraceFile.open("bc-trace01", graph="default", issue="228")
    follower = Transcript(object(), "bc-trace01", "run-1", trace)
    asyncio.run(follower._consume(events()))

    records = _records(trace.path)
    assert [r["kind"] for r in records] == ["thinking", "tool_call", "assistant"]
    assert records[0]["text"] == "First I read the file."
    assert records[0]["thinking_duration_ms"] == 42
    assert records[1]["name"] == "Shell"
    assert records[1]["args"] == {"command": "ls"}
    assert records[1]["result"] == {"stdout": "README.md"}
    assert records[2]["text"] == "Done reading."
    assert all(r["agent_id"] == "bc-trace01" for r in records)


def test_conversation_steps_are_traced_whole(redis_down) -> None:
    pytest.importorskip("cursor_sdk")
    from cursor_sdk.types import (
        AssistantConversationStep,
        AssistantMessage,
        ThinkingConversationStep,
        ThinkingMessage,
        ToolCallConversationStep,
    )

    from CloudFactoryManager.transcript import Transcript

    trace = TraceFile.open("bc-steps01")
    follower = Transcript(object(), "bc-steps01", "run-1", trace)
    follower._log_step(
        ThinkingConversationStep(
            type="thinkingMessage", message=ThinkingMessage(text="plan it")
        )
    )
    follower._log_step(
        ToolCallConversationStep(
            type="toolCall",
            message={"shellToolCall": {"args": {"command": "ls"}, "result": "ok"}},
        )
    )
    follower._log_step(
        AssistantConversationStep(
            type="assistantMessage", message=AssistantMessage(text="all done")
        )
    )
    records = _records(trace.path)
    assert [r["kind"] for r in records] == ["thinking", "tool_call", "assistant"]
    assert records[0]["text"] == "plan it"
    assert records[1]["call"]["shellToolCall"]["args"] == {"command": "ls"}
    assert records[2]["text"] == "all done"


def test_launch_writes_the_run_header_under_graph_and_issue(monkeypatch, redis_down) -> None:
    from CloudFactoryManager import runtime as runtime_module
    from CloudFactoryManager.runtime import CursorCloudFactory

    class _Run:
        id = "run-9"

    class _Agent:
        agent_id = "bc-launch9"

        async def send(self, payload):
            return _Run()

    class _Agents:
        async def create(self, **kwargs):
            return _Agent()

    class _Client:
        agents = _Agents()

    runtime = CursorCloudFactory(api_key="key")
    followed: list = []

    class _Transcript:
        def __init__(self, factory, agent_id, run_id, trace=None) -> None:
            followed.append((agent_id, trace))

        async def follow_send(self, agent, run) -> None:
            return None

    async def fake_client():
        return _Client()

    monkeypatch.setattr(runtime_module, "Transcript", _Transcript)
    monkeypatch.setattr(runtime, "_ensure_client", fake_client)
    monkeypatch.setattr(runtime, "_schedule_follow", lambda _id, coro: coro.close())

    asyncio.run(
        runtime._async_launch(
            model="auto",
            cloud=None,
            instructions="Fix it",
            title="Fix the thing",
            trace_fields={"graph": "mega_cloud", "issue": "228", "order_id": "o-1"},
        )
    )

    path = trace_path(agent_id="bc-launch9", graph="mega_cloud", issue="228")
    header = _records(path)[0]
    assert header["kind"] == "run"
    assert header["run_id"] == "run-9"
    assert header["graph"] == "mega_cloud"
    assert header["issue"] == "228"
    assert header["order_id"] == "o-1"
    assert "Fix it" in header["prompt"]
    assert followed[0][0] == "bc-launch9"
    assert followed[0][1].path == path


def test_work_dispatch_stamps_the_open_graph() -> None:
    from samdesk_ui import cables
    from samdesk_contracts.wire import work
    from samdesk_ui import cables as ui_cables

    class _Bus:
        def work_inputs(self, pin):
            return [{"input_id": "input-1", "graphtype": "CursorCloudFactory"}]

        def graph_name(self):
            return "mega_cloud"

    class _Redis:
        def __init__(self) -> None:
            self.hashes: dict = {}

        def hset(self, key, mapping):
            self.hashes[key] = dict(mapping)

        def publish(self, channel, message):
            return 1

    redis = _Redis()
    cables.bind_graph(_Bus())
    try:
        (order_id,) = ui_cables.dispatch_to_connected_inputs(
            redis,
            "node-1",
            {"repo_url": "https://github.com/acme/widgets", "title": "t", "instructions": "i"},
        )
    finally:
        cables.bind_graph(None)
    fields = redis.hashes[work.work_key(order_id)]
    assert fields["graph"] == "mega_cloud"
    assert work.cloud_order_from_work(fields)["graph"] == "mega_cloud"


def test_canvas_bus_names_the_open_graph() -> None:
    from samdesk_canvas.board.cables import CableGraph

    assert CableGraph().graph_name() == ""
    bus = CableGraph(graph_path=lambda: Path("/x/Graphs/mega_cloud.json"))
    assert bus.graph_name() == "mega_cloud"
