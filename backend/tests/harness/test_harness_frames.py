"""L0.8：phase / todos 帧与 astream 适配。不连 LLM、不连 MCP。"""

from __future__ import annotations

import asyncio

from langchain_core.messages import AIMessage, ToolMessage

from harness_engineering.agent.config import L0_EXCLUDED_TOOLS
from harness_engineering.api_view import stream_adapter as sa
from harness_engineering.api_view.harness_frames import HarnessCursor, frames_from_values


def _run(coro):
    return asyncio.run(coro)


async def _agen(items):
    for item in items:
        yield item


def _frames(chunks):
    cursor = HarnessCursor()
    out = []
    for chunk in chunks:
        out.extend(frames_from_values(chunk, cursor))
    return out


def test_duplicate_phase_emits_once():
    out = _frames([{"phase": "planning"}, {"phase": "planning"}])
    assert out == [{"type": "phase", "phase": "planning", "label": "规划中"}]


def test_phase_sequence_labels():
    out = _frames(
        [
            {"phase": "planning"},
            {"phase": "executing"},
            {"phase": "result"},
        ]
    )
    assert [item["label"] for item in out] == ["规划中", "执行中", "已完成"]


def test_reviewing_is_kept():
    out = _frames([{"phase": "reviewing"}])
    assert out == [{"type": "phase", "phase": "reviewing", "label": "审查中"}]


def test_unknown_phase_dropped():
    assert _frames([{"phase": "nope"}]) == []


def test_todos_normalized_once():
    first = {
        "phase": "planning",
        "todos": [
            {"content": "查询实验室目录", "status": "in_progress"},
            {"content": "汇总开放情况", "status": "complete"},
            {"content": "  ", "status": "pending"},
        ],
    }
    cursor = HarnessCursor()
    first_frames = frames_from_values(first, cursor)
    second_frames = frames_from_values(first, cursor)
    todos = next(item for item in first_frames if item["type"] == "todo_update")
    assert todos["todos"] == [
        {"id": "todo-0", "content": "查询实验室目录", "status": "in_progress"},
        {"id": "todo-1", "content": "汇总开放情况", "status": "completed"},
    ]
    assert second_frames == []


def test_empty_todos_not_emitted():
    assert _frames([{"todos": []}, {"todos": []}]) == []


def test_write_todos_not_excluded():
    assert "write_todos" not in L0_EXCLUDED_TOOLS
    assert "task" not in L0_EXCLUDED_TOOLS


async def _collect_graph(items, **kwargs):
    out = []
    async for item in sa.adapt_graph_stream(_agen(items), thread_id="tid-1", **kwargs):
        out.append(item)
    return out


def test_subgraph_values_ignored():
    items = [
        (("lab-analyst",), "values", {"phase": "executing", "todos": [{"content": "子图步骤", "status": "pending"}]}),
        ((), "values", {"phase": "planning"}),
        (
            (),
            "messages",
            (AIMessage(content="主结论"), {"langgraph_checkpoint_ns": "", "langgraph_node": "model"}),
        ),
    ]
    out = _run(_collect_graph(items))
    phases = [item for item in out if item["type"] == "phase"]
    assert phases == [{"type": "phase", "phase": "planning", "label": "规划中"}]
    assert not any(item["type"] == "todo_update" for item in out)
    assert out[-1] == {"type": "done", "thread_id": "tid-1", "interrupted": False}


def test_subgraph_tool_still_visible_and_phase_before_token():
    items = [
        ((), "values", {"phase": "planning", "todos": [{"content": "查询实验室目录", "status": "in_progress"}]}),
        (
            ("lab-analyst",),
            "messages",
            (
                AIMessage(
                    content="",
                    tool_calls=[{"id": "call-1", "name": "lab_list", "args": {"page": 1}}],
                ),
                {},
            ),
        ),
        (
            ("lab-analyst",),
            "messages",
            (ToolMessage(content='[{"name":"化学实验室"}]', name="lab_list", tool_call_id="call-1"), {}),
        ),
        (
            (),
            "messages",
            (AIMessage(content="有化学实验室"), {"langgraph_checkpoint_ns": ""}),
        ),
    ]
    out = _run(_collect_graph(items))
    types = [item["type"] for item in out]
    assert types.index("phase") < types.index("token")
    assert types.index("todo_update") < types.index("token")
    assert any(item.get("name") == "lab_list" and item["type"] == "tool_start" for item in out)
    assert out[-1]["type"] == "done"


def test_graph_fatal_tool_has_no_done():
    items = [
        (
            (),
            "messages",
            (
                ToolMessage(
                    content='{"error_code":"AUTH_EXPIRED","message":"登录失效"}',
                    name="lab_list",
                    tool_call_id="call-9",
                ),
                {},
            ),
        )
    ]
    out = _run(_collect_graph(items))
    assert out[-1] == {"type": "error", "error_code": "AUTH_EXPIRED"}
    assert not any(item["type"] == "done" for item in out)
    assert "message" not in out[-1]


def test_graph_empty_answer():
    out = _run(_collect_graph([((), "values", {"phase": "result", "messages": []})]))
    assert out[0]["type"] == "phase"
    assert out[-1] == {"type": "error", "error_code": "EMPTY_ANSWER"}


class _FakeAgent:
    def __init__(self, items):
        self.items = items

    async def astream(self, inputs, stream_mode=None, subgraphs=None):
        assert stream_mode == ["messages", "values"]
        assert subgraphs is True
        for item in self.items:
            yield item


def test_stream_agent_reply_uses_astream():
    items = [
        ((), "values", {"phase": "executing"}),
        ((), "messages", (AIMessage(content="你好"), {"langgraph_checkpoint_ns": ""})),
    ]
    out = _run(
        _collect_reply(_FakeAgent(items))
    )
    assert out[0] == {"type": "phase", "phase": "executing", "label": "执行中"}
    assert {"type": "token", "content": "你好"} in out
    assert out[-1] == {"type": "done", "thread_id": "tid-9", "interrupted": False}


async def _collect_reply(agent):
    from app.schemas.ai import ChatMessage

    out = []
    async for item in sa.stream_agent_reply(
        agent,
        [ChatMessage(role="user", content="你好")],
        thread_id="tid-9",
    ):
        out.append(item)
    return out
