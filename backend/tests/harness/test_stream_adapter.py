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


class _ChunkAI:
    """只带 tool_call_chunks 的假 AI 消息，避开 AIMessage 对字段的限制。"""

    type = "ai"
    content = ""
    tool_calls = []

    def __init__(self, pieces, message_id=None):
        self.id = message_id
        self.tool_call_chunks = pieces


def test_tool_args_merged_from_chunks():
    """第一片只有 id/name，后续片只有 args 碎片；拼完整后才有非空 preview 和 subagent_type。"""
    payload = json.dumps(
        {"description": "查实验室", "subagent_type": "lab-analyst"},
        ensure_ascii=False,
    )
    items = [
        _msg(_ChunkAI([{"id": "call-task", "name": "task", "args": "", "index": 0}])),
        _msg(_ChunkAI([{"id": None, "name": None, "args": payload, "index": 0}])),
        _msg(_tool_result("task", "call-task", json.dumps({"ok": True}, ensure_ascii=False))),
    ]
    out = _run(_collect(items))
    starts = [e for e in out if e.get("type") == "tool_start"]
    args_events = [e for e in out if e.get("type") == "tool_args"]
    assert len(starts) == 1
    assert starts[0]["name"] == "task"
    assert len(args_events) == 1
    assert "lab-analyst" in args_events[0]["args_preview"]
    assert args_events[0].get("subagent_type") == "lab-analyst"
    assert args_events[0]["args_preview"] != "{}"


def test_tool_args_isolated_across_messages_same_index():
    """两条 AI 消息都用 index=0 时，不能把 write_todos 的 parts 串进 task。"""
    todos = json.dumps({"todos": [{"content": "x"}]}, ensure_ascii=False)
    task = json.dumps(
        {"subagent_type": "lab-analyst", "description": "查实验室"},
        ensure_ascii=False,
    )
    items = [
        _msg(
            _ChunkAI(
                [
                    {"id": "call-todos", "name": "write_todos", "args": "", "index": 0},
                    {"id": None, "name": None, "args": todos, "index": 0},
                ],
                message_id="msg-1",
            )
        ),
        _msg(
            _ChunkAI(
                [
                    {"id": "call-task", "name": "task", "args": "", "index": 0},
                    {"id": None, "name": None, "args": task, "index": 0},
                ],
                message_id="msg-2",
            )
        ),
        _msg(_tool_result("write_todos", "call-todos", json.dumps({"ok": True}, ensure_ascii=False))),
        _msg(_tool_result("task", "call-task", json.dumps({"ok": True}, ensure_ascii=False))),
    ]
    out = _run(_collect(items))
    args_events = [e for e in out if e.get("type") == "tool_args"]
    by_name = {e["name"]: e for e in args_events}
    assert "write_todos" in by_name
    assert "task" in by_name
    assert by_name["task"].get("subagent_type") == "lab-analyst"
    assert "subagent_type" in by_name["task"]["args_preview"]
    assert "todos" not in by_name["task"]["args_preview"]


def test_tool_args_reset_when_message_id_missing():
    """message.id 缺失时退回 index；call id 变化必须清掉旧 parts。"""
    todos = json.dumps({"todos": [{"content": "x"}]}, ensure_ascii=False)
    task = json.dumps(
        {"subagent_type": "personal-analyst", "description": "查培训"},
        ensure_ascii=False,
    )
    items = [
        _msg(
            _ChunkAI(
                [
                    {"id": "call-todos", "name": "write_todos", "args": "", "index": 0},
                    {"id": None, "name": None, "args": todos, "index": 0},
                ],
                message_id=None,
            )
        ),
        _msg(
            _ChunkAI(
                [
                    {"id": "call-task", "name": "task", "args": "", "index": 0},
                    {"id": None, "name": None, "args": task, "index": 0},
                ],
                message_id=None,
            )
        ),
    ]
    out = _run(_collect(items))
    args_events = [e for e in out if e.get("type") == "tool_args" and e.get("name") == "task"]
    assert len(args_events) == 1
    assert args_events[0].get("subagent_type") == "personal-analyst"
    assert "todos" not in args_events[0]["args_preview"]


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

        async def astream(self, inputs, **kwargs):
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


def test_run_config_carries_metadata():
    """有存档且有 trace 时，astream 同时拿到 thread 和 LangSmith metadata。"""
    from app.schemas.ai import ChatMessage
    from harness_engineering.agent.schema import LabContext
    from harness_engineering.api_view.trace_recorder import TurnTrace

    class _RecordingAgent:
        def __init__(self):
            self.config = None

        async def aget_state(self, config):
            from types import SimpleNamespace

            return SimpleNamespace(values={})

        async def astream(self, inputs, **kwargs):
            self.config = kwargs.get("config")
            yield ((), "values", {"messages": []})

    agent = _RecordingAgent()
    trace = TurnTrace(
        ctx=LabContext(
            user_id=7, username="s", name="s", role="student", today="2026-11-19"
        ),
        messages=[ChatMessage(role="user", content="hi")],
        request_id="r1",
        thread_id="t1",
        model="m",
        writer=None,
    )
    trace.mark_turn("message")

    async def collect():
        async for _ in sa.stream_agent_reply(
            agent,
            [ChatMessage(role="user", content="hi")],
            thread_id="t1",
            checkpoint_key="7:t1",
            trace=trace,
        ):
            pass

    _run(collect())
    cfg = agent.config
    assert cfg["metadata"]["request_id"] == "r1"
    assert cfg["metadata"]["thread_id"] == "t1"
    assert cfg["metadata"]["role"] == "student"
    assert cfg["metadata"]["user_fp"] != "7"
    assert len(cfg["metadata"]["user_fp"]) == 12
    assert cfg["configurable"]["thread_id"] == "7:t1"
    assert "message" in cfg["tags"]
    assert cfg["run_name"] == "turn:message"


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


# ----- L2.7 interrupt / resume / write fallback -----

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.schemas.ai import ChatMessage, ResumeDecision
from harness_engineering.agent.schema import LabContext
from harness_engineering.api_view.interrupts import NormalizedInterrupt
from harness_engineering.api_view.trace_recorder import TurnTrace


def _interrupt(value, interrupt_id="int-1"):
    return SimpleNamespace(id=interrupt_id, value=value)


def _batched(name="reservation_create", args=None, allowed=("approve", "reject")):
    return {
        "action_requests": [
            {
                "name": name,
                "args": args
                or {
                    "lab_id": 4,
                    "date": "2026-11-25",
                    "start_time": "14:00",
                    "end_time": "16:00",
                    "people_count": 4,
                    "purpose": "research",
                },
                "description": "Tool execution requires approval",
            }
        ],
        "review_configs": [{"action_name": name, "allowed_decisions": list(allowed)}],
    }


def _summary_text():
    return "请核对预约信息：\n- 实验室 ID：4\n- 日期：2026-11-25\n\n确认办理吗？"


def _trace():
    return TurnTrace(
        ctx=LabContext(
            user_id=1, username="s", name="S", role="student", today="2026-11-24"
        ),
        messages=[ChatMessage(role="user", content="约一下")],
        request_id="r1",
        thread_id="tid-1",
        model="mock",
    )


def test_interrupt_stream_emits_summary_interrupt_done():
    summary = _summary_text()
    items = [
        _vals(
            {
                "messages": [AIMessage(content=summary)],
                "__interrupt__": (_interrupt(_batched()),),
            },
            namespace=("tools:abc",),
        ),
    ]
    out = _run(_collect(items))
    types = [e["type"] for e in out]
    assert types == ["token", "interrupt", "done"]
    assert out[0]["content"] == summary
    assert out[1]["interrupt_type"] == "reservation_create"
    assert out[-1] == {"type": "done", "thread_id": "tid-1", "interrupted": True}


def test_interrupt_buffered_flushes_before_interrupt():
    summary = _summary_text()
    items = [
        _msg(
            AIMessage(content="草稿正文"),
            {"langgraph_checkpoint_ns": "", "langgraph_node": "model"},
        ),
        _vals(
            {
                "messages": [AIMessage(content=summary)],
                "__interrupt__": (_interrupt(_batched()),),
            }
        ),
    ]
    out = _run(_collect(items, token_mode="buffered"))
    texts = [e.get("content") for e in out if e["type"] == "token"]
    assert texts[0] == "草稿正文"
    assert summary in texts
    assert out[-2]["type"] == "interrupt"
    assert out[-1]["interrupted"] is True


def test_interrupt_does_not_duplicate_summary():
    summary = _summary_text()
    items = [
        _msg(
            AIMessage(content=summary),
            {"langgraph_checkpoint_ns": "", "langgraph_node": "model"},
        ),
        _vals(
            {
                "messages": [AIMessage(content=summary)],
                "__interrupt__": (_interrupt(_batched()),),
            }
        ),
    ]
    out = _run(_collect(items, token_mode="stream"))
    texts = [e.get("content") for e in out if e["type"] == "token"]
    assert texts.count(summary) == 1


def test_parent_and_subgraph_same_id_one_interrupt():
    payload = _batched()
    items = [
        _vals(
            {"__interrupt__": (_interrupt(payload, "same"),)},
            namespace=("tools:abc",),
        ),
        _vals({"__interrupt__": (_interrupt(payload, "same"),)}, namespace=()),
    ]
    out = _run(_collect(items))
    assert sum(1 for e in out if e["type"] == "interrupt") == 1


def test_interrupt_without_model_text_uses_args_summary():
    items = [_vals({"__interrupt__": (_interrupt(_batched()),)})]
    out = _run(_collect(items))
    token = next(e for e in out if e["type"] == "token")
    for needle in ("实验室 ID", "日期", "人数", "确认办理吗"):
        assert needle in token["content"]


def test_interrupt_edit_filtered():
    items = [
        _vals(
            {
                "__interrupt__": (
                    _interrupt(_batched(allowed=("approve", "reject", "edit"))),
                )
            }
        )
    ]
    out = _run(_collect(items))
    frame = next(e for e in out if e["type"] == "interrupt")
    assert frame["allowed_decisions"] == ["approve", "reject"]


def test_multiple_actions_reject_only_stream():
    payload = {
        "action_requests": [
            {"name": "reservation_cancel", "args": {"reservation_id": 1}},
            {"name": "reservation_check_in", "args": {"reservation_id": 2}},
        ],
        "review_configs": [],
    }
    out = _run(_collect([_vals({"__interrupt__": (_interrupt(payload),)})]))
    frame = next(e for e in out if e["type"] == "interrupt")
    assert frame["interrupt_type"] == "multiple"
    assert frame["allowed_decisions"] == ["reject"]


def test_unknown_payload_reject_only_stream():
    out = _run(_collect([_vals({"__interrupt__": (_interrupt({}),)})]))
    frame = next(e for e in out if e["type"] == "interrupt")
    assert frame["interrupt_type"] == "unknown"
    assert frame["allowed_decisions"] == ["reject"]


def test_interrupt_frame_has_no_description():
    payload = _batched()
    payload["action_requests"][0]["description"] = "SECRET_DESC"
    out = _run(_collect([_vals({"__interrupt__": (_interrupt(payload),)})]))
    blob = json.dumps(out, ensure_ascii=False)
    assert "SECRET_DESC" not in blob
    frame = next(e for e in out if e["type"] == "interrupt")
    assert "description" not in frame


def test_interrupt_one_write_start():
    trace = _trace()
    items = [
        _msg(_tool_call("reservation_create", "c1", {"lab_id": 4})),
        _vals({"__interrupt__": (_interrupt(_batched()),)}),
    ]
    out = _run(_collect(items, trace=trace))
    assert any(e["type"] == "tool_start" for e in out)
    assert not any(e["type"] == "tool_result" for e in out)
    assert out[-1]["interrupted"] is True
    call = trace.record()["tool_calls"][0]
    assert call["status"] == "pending_approval"


def test_interrupt_no_empty_answer():
    out = _run(_collect([_vals({"__interrupt__": (_interrupt(_batched()),)})]))
    assert out[-1] == {"type": "done", "thread_id": "tid-1", "interrupted": True}
    assert not any(e.get("error_code") == "EMPTY_ANSWER" for e in out)


def test_write_success_no_final_text_fallback():
    items = [
        _msg(_tool_call("reservation_create", "c1")),
        _msg(
            _tool_result(
                "reservation_create",
                "c1",
                json.dumps(
                    {"ok": True, "id": 12, "status_text": "待审核"},
                    ensure_ascii=False,
                ),
            )
        ),
    ]
    out = _run(_collect(items))
    texts = [e.get("content") for e in out if e["type"] == "token"]
    assert any("已提交预约" in (t or "") for t in texts)
    assert out[-1]["interrupted"] is False


def test_write_unknown_no_final_text_fallback():
    items = [
        _msg(_tool_call("reservation_create", "c1")),
        _msg(
            _tool_result(
                "reservation_create",
                "c1",
                json.dumps(
                    {"ok": False, "error_code": "WRITE_RESULT_UNKNOWN"},
                    ensure_ascii=False,
                ),
            )
        ),
    ]
    out = _run(_collect(items))
    texts = [e.get("content") for e in out if e["type"] == "token"]
    assert any("结果未知" in (t or "") for t in texts)
    assert all("成功" not in (t or "") for t in texts)
    assert out[-1]["interrupted"] is False


def test_write_business_error_no_final_text_fallback():
    items = [
        _msg(_tool_call("reservation_create", "c1")),
        _msg(
            _tool_result(
                "reservation_create",
                "c1",
                json.dumps(
                    {"error_code": "BUSINESS_ERROR", "message": "时段冲突"},
                    ensure_ascii=False,
                ),
            )
        ),
    ]
    out = _run(_collect(items))
    texts = [e.get("content") for e in out if e["type"] == "token"]
    assert any("操作未成功" in (t or "") and "时段冲突" in (t or "") for t in texts)


def test_fatal_auth_before_interrupt_has_no_done():
    err = json.dumps(
        {"error_code": "AUTH_EXPIRED", "message": "过期"}, ensure_ascii=False
    )
    items = [
        _msg(_tool_result("lab_list", "c1", err)),
        _vals({"__interrupt__": (_interrupt(_batched()),)}),
    ]
    out = _run(_collect(items))
    assert out[-1]["type"] == "error"
    assert out[-1]["error_code"] == "AUTH_EXPIRED"
    assert not any(e["type"] == "done" for e in out)


class _ResumeAgent:
    def __init__(self, snapshot, events):
        self.snapshot = snapshot
        self.events = events
        self.inputs = None
        self.astream_called = False

    async def aget_state(self, config):
        return self.snapshot

    async def astream(self, inputs, **kwargs):
        self.astream_called = True
        self.inputs = inputs
        for item in self.events:
            yield item


def _pending_ni(**kwargs):
    defaults = dict(
        interrupt_id="int-1",
        mode="batched",
        interrupt_type="reservation_create",
        action_names=("reservation_create",),
        action_count=1,
        allowed_decisions=("approve", "reject"),
        summary="请核对",
        summary_synthesized=True,
        created_at=datetime.now(timezone.utc),
    )
    defaults.update(kwargs)
    return NormalizedInterrupt(**defaults)


async def _stream_reply(agent, **kwargs):
    out = []
    async for item in sa.stream_agent_reply(
        agent,
        [ChatMessage(role="user", content="hi")],
        thread_id="tid-1",
        checkpoint_key="1:tid-1",
        **kwargs,
    ):
        out.append(item)
    return out


def test_resume_approve_builds_command():
    from langgraph.types import Command

    agent = _ResumeAgent(
        SimpleNamespace(values={}, interrupts=(), created_at=None),
        [_vals({"messages": [AIMessage(content="已提交")]} )],
    )
    out = _run(
        _stream_reply(
            agent,
            resume=ResumeDecision(type="approve"),
            pending=_pending_ni(),
            today=datetime.now().astimezone().date().isoformat(),
        )
    )
    assert isinstance(agent.inputs, Command)
    assert agent.inputs.resume == {"decisions": [{"type": "approve"}]}
    assert out[-1] == {"type": "done", "thread_id": "tid-1", "interrupted": False}


def test_resume_reject_builds_command():
    from langgraph.types import Command

    agent = _ResumeAgent(
        SimpleNamespace(values={}, interrupts=(), created_at=None),
        [_vals({"messages": [AIMessage(content="已取消")]})],
    )
    out = _run(
        _stream_reply(
            agent,
            resume=ResumeDecision(type="reject", message="不要了"),
            pending=_pending_ni(),
            today=datetime.now().astimezone().date().isoformat(),
        )
    )
    assert isinstance(agent.inputs, Command)
    assert agent.inputs.resume == {
        "decisions": [{"type": "reject", "message": "不要了"}]
    }


def test_resume_edit_rejected():
    agent = _ResumeAgent(
        SimpleNamespace(values={}, interrupts=(), created_at=None), []
    )
    out = _run(
        _stream_reply(
            agent,
            resume=ResumeDecision(type="edit", args={"lab_id": 2}),
            pending=_pending_ni(),
            today=datetime.now().astimezone().date().isoformat(),
        )
    )
    assert out[-1]["error_code"] == "DECISION_NOT_ALLOWED"
    assert agent.astream_called is False


def test_resume_expired():
    agent = _ResumeAgent(
        SimpleNamespace(values={}, interrupts=(), created_at=None), []
    )
    out = _run(
        _stream_reply(
            agent,
            resume=ResumeDecision(type="approve"),
            pending=_pending_ni(
                created_at=datetime.now(timezone.utc) - timedelta(days=1)
            ),
            today=datetime.now().astimezone().date().isoformat(),
        )
    )
    assert out[-1]["error_code"] == "INTERRUPT_EXPIRED"
    assert agent.astream_called is False


def test_resume_no_pending():
    agent = _ResumeAgent(
        SimpleNamespace(values={}, interrupts=(), created_at=None), []
    )
    out = _run(
        _stream_reply(
            agent,
            resume=ResumeDecision(type="approve"),
            pending=None,
            today=datetime.now().astimezone().date().isoformat(),
        )
    )
    assert out[-1]["error_code"] == "NO_PENDING_INTERRUPT"


def test_normal_message_on_pending():
    payload = _batched()
    snap = SimpleNamespace(
        values={"messages": [AIMessage(content="x")]},
        interrupts=(_interrupt(payload),),
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    agent = _ResumeAgent(snap, [])
    out = _run(
        _stream_reply(
            agent,
            resume=None,
            today=datetime.now().astimezone().date().isoformat(),
        )
    )
    assert out[-1]["error_code"] == "PENDING_INTERRUPT"
    assert agent.astream_called is False


def test_resume_per_call_shape():
    from langgraph.types import Command

    agent = _ResumeAgent(
        SimpleNamespace(values={}, interrupts=(), created_at=None),
        [_vals({"messages": [AIMessage(content="ok")]})],
    )
    _run(
        _stream_reply(
            agent,
            resume=ResumeDecision(type="approve"),
            pending=_pending_ni(mode="per_call", interrupt_id="abc"),
            today=datetime.now().astimezone().date().isoformat(),
        )
    )
    assert isinstance(agent.inputs, Command)
    assert agent.inputs.resume == {"abc": {"type": "approve"}}
