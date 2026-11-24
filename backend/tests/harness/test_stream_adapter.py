"""stream_adapter 单元测试：合成图流，不连 LLM/MCP。"""

from __future__ import annotations

import asyncio
import json

from langchain_core.messages import AIMessage, ToolMessage

from harness_engineering.api_view import stream_adapter as sa


def _run(coro):
    return asyncio.run(coro)


async def _collect(items, **kwargs):
    out = []
    async for item in sa.adapt_graph_stream(_agen(items), thread_id="tid-1", **kwargs):
        out.append(item)
    return out


async def _agen(items):
    for item in items:
        yield item


def _msg(message, metadata=None, namespace=()):
    return (namespace, "messages", (message, metadata or {}))


def _vals(payload, namespace=()):
    return (namespace, "values", payload)


def _tool_call(name, call_id, args=None):
    return AIMessage(
        content="",
        tool_calls=[{"id": call_id, "name": name, "args": args or {}}],
    )


def _tool_result(name, call_id, content):
    return ToolMessage(content=content, name=name, tool_call_id=call_id)


def test_main_token_stream_and_done():
    items = [
        _msg(
            AIMessage(content="你好"),
            {"langgraph_checkpoint_ns": "", "langgraph_node": "model"},
        ),
    ]
    out = _run(_collect(items, token_mode="stream"))
    assert out[0] == {"type": "token", "content": "你好"}
    assert out[-1] == {"type": "done", "thread_id": "tid-1", "interrupted": False}


def test_subgraph_token_dropped():
    items = [
        _msg(
            AIMessage(content="子图正文"),
            {
                "langgraph_checkpoint_ns": "tools:abc|model_request:1",
                "langgraph_node": "model",
            },
            namespace=("lab-analyst",),
        ),
        _vals({"messages": [AIMessage(content="主结论")]}),
    ]
    out = _run(_collect(items, token_mode="stream"))
    texts = [e.get("content") for e in out if e.get("type") == "token"]
    assert texts == ["主结论"]
    assert "子图正文" not in texts


def test_tool_events_and_chinese_label():
    items = [
        _msg(_tool_call("lab_get_today", "call-1")),
        _msg(_tool_result("lab_get_today", "call-1", json.dumps({"open_count": 2}, ensure_ascii=False))),
        _vals({"messages": [AIMessage(content="今天开了2个")]}),
    ]
    out = _run(_collect(items))
    start = next(e for e in out if e["type"] == "tool_start")
    assert start["label"] == "查询今日开放"
    end = next(e for e in out if e["type"] == "tool_end")
    assert end["preview"].startswith("：")
    assert len(end["preview"]) <= 122


def test_auth_expired_stops_without_done():
    invalidated = {"n": 0}
    err = json.dumps(
        {"error_code": "AUTH_EXPIRED", "message": "过期"}, ensure_ascii=False
    )
    items = [
        _msg(_tool_result("lab_list", "c1", err)),
        _msg(AIMessage(content="不该出现"), {"langgraph_checkpoint_ns": ""}),
    ]
    out = _run(
        _collect(
            items,
            on_auth_expired=lambda: invalidated.__setitem__("n", 1),
        )
    )
    assert invalidated["n"] == 1
    assert out[-1]["type"] == "error"
    assert out[-1]["error_code"] == "AUTH_EXPIRED"
    assert "message" not in out[-1]
    assert not any(e.get("type") == "done" for e in out)
    assert not any(e.get("type") == "token" for e in out)


def test_all_wired_tools_have_labels():
    from harness_engineering.agent.main_agent import ALLOWED_READ_TOOLS, WRITE_TOOLS

    assert set(sa._TOOL_LABELS) == (
        ALLOWED_READ_TOOLS | WRITE_TOOLS | {"task", "write_todos"}
    )
    assert sa._TOOL_LABELS["reservation_create"] == "创建预约"
    assert sa._TOOL_LABELS["reservation_cancel"] == "取消预约"
    assert sa._TOOL_LABELS["reservation_check_in"] == "预约签到"
    assert sa._TOOL_LABELS["reservation_check_out"] == "预约签退"
    assert sa._TOOL_LABELS["lab_get_detail"] == "查询实验室详情"
    assert sa._TOOL_LABELS["lab_get_open_status"] == "查询开放状态"
    assert sa._TOOL_LABELS["lab_get_weekly_schedule"] == "查询周作息"
    assert sa._TOOL_LABELS["equipment_list"] == "查询设备"
    assert sa._TOOL_LABELS["reservation_check_availability"] == "查询可约情况"
    assert sa._TOOL_LABELS["reservation_list_mine"] == "查询我的预约"
    assert sa._TOOL_LABELS["reservation_no_show_status"] == "查询爽约状态"
    assert sa._TOOL_LABELS["search_lab_docs"] == "检索知识库"


def test_private_tool_chinese_label():
    items = [
        _msg(_tool_call("training_list_mine", "call-t")),
        _msg(
            _tool_result(
                "training_list_mine",
                "call-t",
                json.dumps({"total": 0, "items": []}, ensure_ascii=False),
            )
        ),
        _vals({"messages": [AIMessage(content="暂无培训记录")]}),
    ]
    out = _run(_collect(items))
    start = next(e for e in out if e["type"] == "tool_start")
    assert start["label"] == "查询我的培训记录"


def test_private_tool_auth_expired_stops():
    invalidated = {"n": 0}
    err = json.dumps(
        {"error_code": "AUTH_EXPIRED", "message": "过期"}, ensure_ascii=False
    )
    items = [
        _msg(_tool_result("training_list_mine", "c1", err)),
        _msg(AIMessage(content="不该出现"), {"langgraph_checkpoint_ns": ""}),
    ]
    out = _run(
        _collect(
            items,
            on_auth_expired=lambda: invalidated.__setitem__("n", 1),
        )
    )
    assert invalidated["n"] == 1
    assert any(e.get("type") == "error" for e in out)
    assert not any(e.get("type") == "done" for e in out)
    assert not any(e.get("type") == "token" for e in out)


def test_business_error_continues():
    err = json.dumps(
        {"error_code": "BUSINESS_ERROR", "message": "业务失败"}, ensure_ascii=False
    )
    items = [
        _msg(_tool_result("lab_list", "c1", err)),
        _msg(AIMessage(content="查不到"), {"langgraph_checkpoint_ns": ""}),
    ]
    out = _run(_collect(items))
    result = next(e for e in out if e["type"] == "tool_result")
    assert result["ok"] is False
    assert any(e.get("type") == "token" for e in out)
    assert out[-1]["type"] == "done"


def test_zero_stream_token_backfill_from_final():
    items = [
        _vals({"messages": [AIMessage(content="补发正文")]}),
    ]
    out = _run(_collect(items, token_mode="stream"))
    assert {"type": "token", "content": "补发正文"} in out
    assert out[-1]["type"] == "done"


def test_trace_success_and_subgraph_ignored():
    from app.schemas.ai import ChatMessage
    from harness_engineering.agent.schema import LabContext
    from harness_engineering.api_view.trace_recorder import TurnTrace

    trace = TurnTrace(
        ctx=LabContext(user_id=1, username="s", name="s", role="student", today="2026-11-19"),
        messages=[ChatMessage(role="user", content="有哪些实验室")],
        request_id="r",
        thread_id="tid-1",
        model="m",
        writer=None,
    )
    items = [
        _msg(_tool_call("lab_list", "c1", {"page": 1})),
        _msg(_tool_result("lab_list", "c1", json.dumps({"total": 1}))),
        _msg(
            AIMessage(content="子图不该记"),
            {"langgraph_checkpoint_ns": "tools:1|model"},
            namespace=("lab-analyst",),
        ),
        _msg(AIMessage(content="实验室A"), {"langgraph_checkpoint_ns": ""}),
    ]
    out = _run(_collect(items, trace=trace))
    assert out[-1]["type"] == "done"
    rec = trace.record()
    assert rec["outcome"] == "success"
    assert rec["token_emitted"] is True
    assert rec["tool_calls"][0]["name"] == "lab_list"
    assert rec["tool_calls"][0]["status"] == "done"
    dumped = json.dumps(rec, ensure_ascii=False)
    assert "子图不该记" not in dumped


def test_trace_auth_expired():
    from app.schemas.ai import ChatMessage
    from harness_engineering.agent.schema import LabContext
    from harness_engineering.api_view.trace_recorder import TurnTrace

    trace = TurnTrace(
        ctx=LabContext(user_id=1, username="s", name="s", role="student", today="2026-11-19"),
        messages=[ChatMessage(role="user", content="hi")],
        request_id="r",
        thread_id="tid-1",
        model="m",
    )
    err = json.dumps(
        {"error_code": "AUTH_EXPIRED", "message": "过期"}, ensure_ascii=False
    )
    items = [_msg(_tool_result("lab_list", "c1", err))]
    invalidated = {"n": 0}
    out = _run(
        _collect(
            items,
            trace=trace,
            on_auth_expired=lambda: invalidated.__setitem__("n", 1),
        )
    )
    assert invalidated["n"] == 1
    assert out[-1]["type"] == "error"
    assert out[-1]["error_code"] == "AUTH_EXPIRED"
    assert trace.record()["outcome"] == "error"
    assert trace.record()["error"]["code"] == "AUTH_EXPIRED"


def test_trace_empty_answer():
    from app.schemas.ai import ChatMessage
    from harness_engineering.agent.schema import LabContext
    from harness_engineering.api_view.trace_recorder import TurnTrace

    trace = TurnTrace(
        ctx=LabContext(user_id=1, username="s", name="s", role="student", today="2026-11-19"),
        messages=[ChatMessage(role="user", content="hi")],
        request_id="r",
        thread_id="tid-1",
        model="m",
    )
    out = _run(_collect([], trace=trace))
    assert out[-1]["error_code"] == "EMPTY_ANSWER"
    assert trace.record()["outcome"] == "error"


def _trace():
    from app.schemas.ai import ChatMessage
    from harness_engineering.agent.schema import LabContext
    from harness_engineering.api_view.trace_recorder import TurnTrace

    return TurnTrace(
        ctx=LabContext(user_id=1, username="s", name="s", role="student", today="2026-11-19"),
        messages=[ChatMessage(role="user", content="hi")],
        request_id="r",
        thread_id="tid-1",
        model="m",
        writer=None,
    )


def test_trace_upstream_stops():
    trace = _trace()
    err = json.dumps(
        {"error_code": "UPSTREAM_UNAVAILABLE", "message": "down"},
        ensure_ascii=False,
    )
    items = [_msg(_tool_result("lab_list", "c1", err))]
    out = _run(_collect(items, trace=trace))
    assert out[-1]["type"] == "error"
    assert out[-1]["error_code"] == "UPSTREAM_UNAVAILABLE"
    assert not any(e.get("type") == "done" for e in out)
    assert trace.record()["outcome"] == "error"
    assert trace.record()["error"]["code"] == "UPSTREAM_UNAVAILABLE"


def test_trace_business_error_still_success():
    trace = _trace()
    err = json.dumps(
        {"error_code": "BUSINESS_ERROR", "message": "业务失败"},
        ensure_ascii=False,
    )
    items = [
        _msg(_tool_result("lab_list", "c1", err)),
        _msg(AIMessage(content="查不到"), {"langgraph_checkpoint_ns": ""}),
    ]
    out = _run(_collect(items, trace=trace))
    assert out[-1]["type"] == "done"
    rec = trace.record()
    assert rec["outcome"] == "success"
    assert rec["error"] is None
    assert rec["tool_calls"][0]["status"] == "error"
    assert rec["tool_calls"][0]["error_code"] == "BUSINESS_ERROR"


def test_trace_cancelled():
    import pytest

    trace = _trace()

    async def boom():
        raise asyncio.CancelledError()
        yield  # pragma: no cover

    async def run():
        with pytest.raises(asyncio.CancelledError):
            async for _ in sa.adapt_graph_stream(boom(), thread_id="t", trace=trace):
                pass

    _run(run())
    assert trace.record()["outcome"] == "cancelled"
    assert trace.record()["error"]["code"] == "CANCELLED"


def test_trace_none_same_as_default():
    items = [
        _msg(AIMessage(content="你好"), {"langgraph_checkpoint_ns": ""}),
    ]
    plain = _run(_collect(items))
    explicit = _run(_collect(items, trace=None))
    assert plain == explicit
    assert plain[-1] == {"type": "done", "thread_id": "tid-1", "interrupted": False}


def test_trace_write_failure_does_not_stop_sse():
    from app.schemas.ai import ChatMessage
    from harness_engineering.agent.schema import LabContext
    from harness_engineering.api_view.trace_recorder import TurnTrace

    class BoomWriter:
        enabled = True

        async def write(self, record):
            raise RuntimeError("disk")

    trace = TurnTrace(
        ctx=LabContext(user_id=1, username="s", name="s", role="student", today="2026-11-19"),
        messages=[ChatMessage(role="user", content="hi")],
        request_id="r",
        thread_id="tid-1",
        model="m",
        writer=BoomWriter(),
    )
    items = [
        _msg(AIMessage(content="你好"), {"langgraph_checkpoint_ns": ""}),
    ]
    out = _run(_collect(items, trace=trace))
    assert out[-1]["type"] == "done"
    assert trace.record()["outcome"] == "success"


def test_rubric_goes_into_inputs_and_absence_omits_key():
    class FakeAgent:
        def __init__(self):
            self.inputs = None

        async def astream(self, inputs, stream_mode=None, subgraphs=None):
            self.inputs = inputs
            yield (
                (),
                "messages",
                (
                    AIMessage(content="答"),
                    {"langgraph_checkpoint_ns": "", "langgraph_node": "model"},
                ),
            )

    from app.schemas.ai import ChatMessage

    agent = FakeAgent()

    async def collect(target, **kwargs):
        return [
            event
            async for event in sa.stream_agent_reply(
                target,
                [ChatMessage(role="user", content="爽约规则")],
                thread_id="t",
                **kwargs,
            )
        ]

    out = _run(collect(agent, rubric="- criterion"))
    assert agent.inputs["rubric"] == "- criterion"
    assert out[-1]["type"] == "done"

    bare = FakeAgent()
    _run(collect(bare))
    assert "rubric" not in bare.inputs


def test_grader_text_not_streamed():
    secret = AIMessage(
        content="GRADER_SECRET",
        additional_kwargs={"lc_source": "rubric_grader"},
    )
    items = [
        _msg(secret, {"langgraph_node": "rubric", "langgraph_checkpoint_ns": ""}),
        _msg(
            AIMessage(content="最终回答"),
            {"langgraph_checkpoint_ns": "", "langgraph_node": "model"},
        ),
        _vals({"messages": [secret, AIMessage(content="最终回答")]}),
    ]
    out = _run(_collect(items, token_mode="buffered", rubric="- c"))
    blob = json.dumps(out, ensure_ascii=False)
    assert "GRADER_SECRET" not in blob
    texts = [e.get("content") for e in out if e.get("type") == "token"]
    assert texts == ["最终回答"]


def test_buffered_rubric_prefers_final_answer():
    items = [
        _msg(
            AIMessage(content="草稿"),
            {"langgraph_checkpoint_ns": "", "langgraph_node": "model"},
        ),
        _msg(
            AIMessage(content="修订"),
            {"langgraph_checkpoint_ns": "", "langgraph_node": "model"},
        ),
        _vals(
            {
                "messages": [
                    AIMessage(content="草稿"),
                    AIMessage(content="修订"),
                ]
            }
        ),
    ]
    out = _run(_collect(items, token_mode="buffered", rubric="- c"))
    texts = [e.get("content") for e in out if e.get("type") == "token"]
    assert texts == ["修订"]


def test_no_checkpoint_key_keeps_full_input():
    """S1：没开存档时不传 config，消息仍是全量。"""
    from app.schemas.ai import ChatMessage

    class Fake:
        def __init__(self):
            self.inputs = None
            self.kwargs = None

        async def astream(self, inputs, **kwargs):
            self.inputs = inputs
            self.kwargs = kwargs
            yield (
                (),
                "messages",
                (AIMessage(content="答"), {"langgraph_checkpoint_ns": ""}),
            )

    agent = Fake()
    messages = [
        ChatMessage(role="user", content="第一句"),
        ChatMessage(role="assistant", content="上一轮"),
        ChatMessage(role="user", content="这一句"),
    ]

    async def collect():
        return [
            event
            async for event in sa.stream_agent_reply(
                agent, messages, thread_id="public-id"
            )
        ]

    out = _run(collect())
    assert "config" not in agent.kwargs
    assert len(agent.inputs["messages"]) == 3
    assert out[-1] == {"type": "done", "thread_id": "public-id", "interrupted": False}


def test_empty_checkpoint_still_sends_full_history():
    """S2/S4：key 已有但还没有存档，首轮多条历史整段灌进去。"""
    from types import SimpleNamespace

    from app.schemas.ai import ChatMessage

    class Fake:
        def __init__(self):
            self.inputs = None
            self.config = None

        async def aget_state(self, config):
            self.config = config
            return SimpleNamespace(values={})

        async def astream(self, inputs, **kwargs):
            self.inputs = inputs
            yield (
                (),
                "messages",
                (AIMessage(content="答"), {"langgraph_checkpoint_ns": ""}),
            )

    agent = Fake()
    messages = [
        ChatMessage(role="user", content="历史"),
        ChatMessage(role="assistant", content="回答"),
        ChatMessage(role="user", content="新的"),
    ]

    async def collect():
        return [
            event
            async for event in sa.stream_agent_reply(
                agent,
                messages,
                thread_id="public-id",
                checkpoint_key="7:public-id",
            )
        ]

    out = _run(collect())
    assert agent.config == {"configurable": {"thread_id": "7:public-id"}}
    assert len(agent.inputs["messages"]) == 3
    assert out[-1]["thread_id"] == "public-id"


def test_existing_checkpoint_sends_only_last_user():
    """S3：已有历史时只追加最后一条 user。"""
    from types import SimpleNamespace

    from app.schemas.ai import ChatMessage
    from langchain_core.messages import HumanMessage

    class Fake:
        def __init__(self):
            self.inputs = None

        async def aget_state(self, config):
            return SimpleNamespace(
                values={"messages": [HumanMessage(content="旧")], "phase": "result"}
            )

        async def astream(self, inputs, **kwargs):
            self.inputs = inputs
            yield (
                (),
                "messages",
                (AIMessage(content="新答"), {"langgraph_checkpoint_ns": ""}),
            )

    agent = Fake()

    async def collect():
        return [
            event
            async for event in sa.stream_agent_reply(
                agent,
                [
                    ChatMessage(role="user", content="旧"),
                    ChatMessage(role="assistant", content="旧答"),
                    ChatMessage(role="user", content="只发这句"),
                ],
                thread_id="public-id",
                checkpoint_key="7:public-id",
            )
        ]

    _run(collect())
    assert len(agent.inputs["messages"]) == 1
    assert agent.inputs["messages"][0].content == "只发这句"


def test_baseline_read_failure_is_unavailable():
    """S5：读状态失败不退回全量输入。"""
    from app.schemas.ai import ChatMessage
    from harness_engineering.api_view.checkpointer import CheckpointUnavailable

    class Fake:
        async def aget_state(self, config):
            raise RuntimeError("sqlite locked")

    async def collect():
        async for _ in sa.stream_agent_reply(
            Fake(),
            [ChatMessage(role="user", content="hi")],
            thread_id="public-id",
            checkpoint_key="7:public-id",
        ):
            pass

    with __import__("pytest").raises(CheckpointUnavailable) as exc:
        _run(collect())
    assert exc.value.code == "CHECKPOINTER_UNAVAILABLE"


def test_baseline_does_not_replay_old_phase_todos_or_answer():
    """S6/S7/S8：旧 phase、旧待办、旧回答不在新一轮重发；待办真变了才发。"""
    old_todos = [{"content": "查实验室", "status": "pending"}]
    new_todos = [{"content": "查实验室", "status": "completed"}]
    baseline = sa._Baseline(
        exists=True,
        message_count=2,
        phase="result",
        todos=tuple(old_todos),
    )
    items = [
        (
            (),
            "values",
            {
                "phase": "result",
                "todos": old_todos,
                "messages": [
                    AIMessage(content="旧回答"),
                    AIMessage(content="占位"),
                    AIMessage(content="新回答"),
                ],
            },
        ),
        (
            (),
            "values",
            {
                "phase": "executing",
                "todos": new_todos,
                "messages": [
                    AIMessage(content="旧回答"),
                    AIMessage(content="占位"),
                    AIMessage(content="新回答"),
                ],
            },
        ),
    ]
    out = _run(_collect(items, baseline=baseline, token_mode="buffered"))
    phases = [e for e in out if e["type"] == "phase"]
    todos = [e for e in out if e["type"] == "todo_update"]
    texts = [e.get("content") for e in out if e["type"] == "token"]
    assert phases == [{"type": "phase", "phase": "executing", "label": "执行中"}]
    assert len(todos) == 1
    assert todos[0]["todos"][0]["status"] == "completed"
    assert texts == ["新回答"]
    assert out[-1]["thread_id"] == "tid-1"


def test_cancelled_error_propagates():
    async def boom():
        raise asyncio.CancelledError()
        yield  # pragma: no cover

    async def run():
        with __import__("pytest").raises(asyncio.CancelledError):
            async for _ in sa.adapt_graph_stream(boom(), thread_id="t"):
                pass

    _run(run())
