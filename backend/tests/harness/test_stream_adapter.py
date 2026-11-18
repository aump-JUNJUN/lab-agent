"""stream_adapter 单元测试：合成事件，不连 LLM/MCP。"""

from __future__ import annotations

import asyncio
import json

from langchain_core.messages import AIMessage

from harness_engineering.api_view import stream_adapter as sa


def _run(coro):
    return asyncio.run(coro)


async def _collect(events, **kwargs):
    out = []
    async for item in sa.adapt_events(events, thread_id="tid-1", **kwargs):
        out.append(item)
    return out


async def _agen(items):
    for item in items:
        yield item


def test_main_token_stream_and_done():
    events = [
        {
            "event": "on_chat_model_stream",
            "name": "model",
            "run_id": "1",
            "data": {"chunk": AIMessage(content="你好")},
            "metadata": {"langgraph_checkpoint_ns": "", "langgraph_node": "model"},
        },
        {
            "event": "on_chain_end",
            "name": "lab-main-agent",
            "run_id": "root",
            "data": {"output": {"messages": [AIMessage(content="你好")]}},
            "metadata": {"langgraph_checkpoint_ns": ""},
        },
    ]
    out = _run(_collect(_agen(events), token_mode="stream"))
    assert out[0] == {"type": "token", "content": "你好"}
    assert out[-1] == {"type": "done", "thread_id": "tid-1"}


def test_subgraph_token_dropped():
    events = [
        {
            "event": "on_chat_model_stream",
            "name": "model",
            "run_id": "1",
            "data": {"chunk": AIMessage(content="子图正文")},
            "metadata": {
                "langgraph_checkpoint_ns": "tools:abc|model_request:1",
                "langgraph_node": "model",
            },
        },
        {
            "event": "on_chain_end",
            "name": "lab-main-agent",
            "run_id": "root",
            "data": {"output": {"messages": [AIMessage(content="主结论")]}},
            "metadata": {"langgraph_checkpoint_ns": ""},
        },
    ]
    out = _run(_collect(_agen(events), token_mode="stream"))
    texts = [e.get("content") for e in out if e.get("type") == "token"]
    assert texts == ["主结论"]
    assert "子图正文" not in texts


def test_tool_events_and_chinese_label():
    events = [
        {
            "event": "on_tool_start",
            "name": "lab_get_today",
            "run_id": "call-1",
            "data": {"input": {}},
            "metadata": {},
        },
        {
            "event": "on_tool_end",
            "name": "lab_get_today",
            "run_id": "call-1",
            "data": {"output": json.dumps({"open_count": 2}, ensure_ascii=False)},
            "metadata": {},
        },
        {
            "event": "on_chain_end",
            "name": "lab-main-agent",
            "run_id": "root",
            "data": {"output": {"messages": [AIMessage(content="今天开了2个")]}},
            "metadata": {"langgraph_checkpoint_ns": ""},
        },
    ]
    out = _run(_collect(_agen(events)))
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
    events = [
        {
            "event": "on_tool_end",
            "name": "lab_list",
            "run_id": "c1",
            "data": {"output": err},
            "metadata": {},
        },
        {
            "event": "on_chat_model_stream",
            "name": "model",
            "run_id": "m",
            "data": {"chunk": AIMessage(content="不该出现")},
            "metadata": {"langgraph_checkpoint_ns": ""},
        },
    ]
    out = _run(
        _collect(
            _agen(events),
            on_auth_expired=lambda: invalidated.__setitem__("n", 1),
        )
    )
    assert invalidated["n"] == 1
    assert out[-1]["type"] == "error"
    assert out[-1]["error_code"] == "AUTH_EXPIRED"
    assert "message" not in out[-1]
    assert not any(e.get("type") == "done" for e in out)
    assert not any(e.get("type") == "token" for e in out)


def test_private_tool_chinese_label():
    events = [
        {
            "event": "on_tool_start",
            "name": "training_list_mine",
            "run_id": "call-t",
            "data": {"input": {}},
            "metadata": {},
        },
        {
            "event": "on_tool_end",
            "name": "training_list_mine",
            "run_id": "call-t",
            "data": {"output": json.dumps({"total": 0, "items": []}, ensure_ascii=False)},
            "metadata": {},
        },
        {
            "event": "on_chain_end",
            "name": "lab-main-agent",
            "run_id": "root",
            "data": {"output": {"messages": [AIMessage(content="暂无培训记录")]}},
            "metadata": {"langgraph_checkpoint_ns": ""},
        },
    ]
    out = _run(_collect(_agen(events)))
    start = next(e for e in out if e["type"] == "tool_start")
    assert start["label"] == "查询我的培训记录"


def test_private_tool_auth_expired_stops():
    invalidated = {"n": 0}
    err = json.dumps(
        {"error_code": "AUTH_EXPIRED", "message": "过期"}, ensure_ascii=False
    )
    events = [
        {
            "event": "on_tool_end",
            "name": "training_list_mine",
            "run_id": "c1",
            "data": {"output": err},
            "metadata": {},
        },
        {
            "event": "on_chat_model_stream",
            "name": "model",
            "run_id": "m",
            "data": {"chunk": AIMessage(content="不该出现")},
            "metadata": {"langgraph_checkpoint_ns": ""},
        },
    ]
    out = _run(
        _collect(
            _agen(events),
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
    events = [
        {
            "event": "on_tool_end",
            "name": "lab_list",
            "run_id": "c1",
            "data": {"output": err},
            "metadata": {},
        },
        {
            "event": "on_chat_model_stream",
            "name": "model",
            "run_id": "m",
            "data": {"chunk": AIMessage(content="查不到")},
            "metadata": {"langgraph_checkpoint_ns": ""},
        },
    ]
    out = _run(_collect(_agen(events)))
    result = next(e for e in out if e["type"] == "tool_result")
    assert result["ok"] is False
    assert any(e.get("type") == "token" for e in out)
    assert out[-1]["type"] == "done"


def test_zero_stream_token_backfill_from_final():
    events = [
        {
            "event": "on_chain_end",
            "name": "lab-main-agent",
            "run_id": "root",
            "data": {"output": {"messages": [AIMessage(content="补发正文")]}},
            "metadata": {"langgraph_checkpoint_ns": ""},
        },
    ]
    out = _run(_collect(_agen(events), token_mode="stream"))
    assert {"type": "token", "content": "补发正文"} in out
    assert out[-1]["type"] == "done"


def test_trace_success_and_subgraph_ignored():
    from app.schemas.ai import ChatMessage
    from harness_engineering.agent.schema import LabContext
    from harness_engineering.api_view.trace_recorder import TurnTrace

    trace = TurnTrace(
        ctx=LabContext(user_id=1, username="s", name="s", role="student"),
        messages=[ChatMessage(role="user", content="有哪些实验室")],
        request_id="r",
        thread_id="tid-1",
        model="m",
        writer=None,
    )
    events = [
        {
            "event": "on_tool_start",
            "name": "lab_list",
            "run_id": "c1",
            "data": {"input": {"page": 1}},
            "metadata": {},
        },
        {
            "event": "on_tool_end",
            "name": "lab_list",
            "run_id": "c1",
            "data": {"output": json.dumps({"total": 1})},
            "metadata": {},
        },
        {
            "event": "on_chat_model_stream",
            "name": "model",
            "run_id": "sub",
            "data": {"chunk": AIMessage(content="子图不该记")},
            "metadata": {"langgraph_checkpoint_ns": "tools:1|model"},
        },
        {
            "event": "on_chat_model_stream",
            "name": "model",
            "run_id": "main",
            "data": {"chunk": AIMessage(content="实验室A")},
            "metadata": {"langgraph_checkpoint_ns": ""},
        },
    ]
    out = _run(_collect(_agen(events), trace=trace))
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
        ctx=LabContext(user_id=1, username="s", name="s", role="student"),
        messages=[ChatMessage(role="user", content="hi")],
        request_id="r",
        thread_id="tid-1",
        model="m",
    )
    err = json.dumps(
        {"error_code": "AUTH_EXPIRED", "message": "过期"}, ensure_ascii=False
    )
    events = [
        {
            "event": "on_tool_end",
            "name": "lab_list",
            "run_id": "c1",
            "data": {"output": err},
            "metadata": {},
        }
    ]
    invalidated = {"n": 0}
    out = _run(
        _collect(
            _agen(events),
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
        ctx=LabContext(user_id=1, username="s", name="s", role="student"),
        messages=[ChatMessage(role="user", content="hi")],
        request_id="r",
        thread_id="tid-1",
        model="m",
    )
    out = _run(_collect(_agen([]), trace=trace))
    assert out[-1]["error_code"] == "EMPTY_ANSWER"
    assert trace.record()["outcome"] == "error"


def _trace():
    from app.schemas.ai import ChatMessage
    from harness_engineering.agent.schema import LabContext
    from harness_engineering.api_view.trace_recorder import TurnTrace

    return TurnTrace(
        ctx=LabContext(user_id=1, username="s", name="s", role="student"),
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
    events = [
        {
            "event": "on_tool_end",
            "name": "lab_list",
            "run_id": "c1",
            "data": {"output": err},
            "metadata": {},
        }
    ]
    out = _run(_collect(_agen(events), trace=trace))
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
    events = [
        {
            "event": "on_tool_end",
            "name": "lab_list",
            "run_id": "c1",
            "data": {"output": err},
            "metadata": {},
        },
        {
            "event": "on_chat_model_stream",
            "name": "model",
            "run_id": "m",
            "data": {"chunk": AIMessage(content="查不到")},
            "metadata": {"langgraph_checkpoint_ns": ""},
        },
    ]
    out = _run(_collect(_agen(events), trace=trace))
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
            async for _ in sa.adapt_events(boom(), thread_id="t", trace=trace):
                pass

    _run(run())
    assert trace.record()["outcome"] == "cancelled"
    assert trace.record()["error"]["code"] == "CANCELLED"


def test_trace_none_same_as_default():
    events = [
        {
            "event": "on_chat_model_stream",
            "name": "model",
            "run_id": "1",
            "data": {"chunk": AIMessage(content="你好")},
            "metadata": {"langgraph_checkpoint_ns": ""},
        }
    ]
    plain = _run(_collect(_agen(events)))
    explicit = _run(_collect(_agen(events), trace=None))
    assert plain == explicit
    assert plain[-1] == {"type": "done", "thread_id": "tid-1"}


def test_trace_write_failure_does_not_stop_sse():
    from app.schemas.ai import ChatMessage
    from harness_engineering.agent.schema import LabContext
    from harness_engineering.api_view.trace_recorder import TurnTrace

    class BoomWriter:
        enabled = True

        async def write(self, record):
            raise RuntimeError("disk")

    trace = TurnTrace(
        ctx=LabContext(user_id=1, username="s", name="s", role="student"),
        messages=[ChatMessage(role="user", content="hi")],
        request_id="r",
        thread_id="tid-1",
        model="m",
        writer=BoomWriter(),
    )
    events = [
        {
            "event": "on_chat_model_stream",
            "name": "model",
            "run_id": "1",
            "data": {"chunk": AIMessage(content="你好")},
            "metadata": {"langgraph_checkpoint_ns": ""},
        }
    ]
    out = _run(_collect(_agen(events), trace=trace))
    assert out[-1]["type"] == "done"
    assert trace.record()["outcome"] == "success"


def test_cancelled_error_propagates():
    async def boom():
        raise asyncio.CancelledError()
        yield  # pragma: no cover

    async def run():
        with __import__("pytest").raises(asyncio.CancelledError):
            async for _ in sa.adapt_events(boom(), thread_id="t"):
                pass

    _run(run())
