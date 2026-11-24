"""结果未知：提示词契约 + 适配器兜底。真实 LLM 场景留给 smoke --live-unknown。"""

from __future__ import annotations

import asyncio
import json

from langchain_core.messages import AIMessage, ToolMessage

from harness_engineering.agent.subagents.loader import load_subagent_configs
from harness_engineering.api_view import stream_adapter as sa
from harness_engineering.api_view.interrupts import write_fallback_text
from harness_engineering.api_view.trace_recorder import TurnTrace
from harness_engineering.agent.schema import LabContext
from app.schemas.ai import ChatMessage


def _run(coro):
    return asyncio.run(coro)


def test_clerk_prompt_requires_query_before_claim():
    configs = load_subagent_configs(write_enabled=True)
    cfg = next(c for c in configs if c.get("name") == "reservation-clerk")
    prompt = cfg["system_prompt"]
    assert "WRITE_RESULT_UNKNOWN" in prompt
    assert "reservation_list_mine" in prompt
    assert "不得直接说成功" in prompt or "禁止说成功" in prompt
    assert "不得自动重试" in prompt or "禁止自动重试" in prompt


def test_unknown_result_fallback_does_not_say_success():
    events = [
        {
            "name": "reservation_create",
            "ok": False,
            "error_code": "WRITE_RESULT_UNKNOWN",
            "src": {},
        }
    ]
    text = write_fallback_text(events)
    assert "结果未知" in text
    assert "成功" not in text


def test_unknown_tool_result_not_fatal():
    async def agen():
        yield (
            (),
            "messages",
            (
                ToolMessage(
                    content=json.dumps(
                        {"error_code": "WRITE_RESULT_UNKNOWN", "message": "未知"},
                        ensure_ascii=False,
                    ),
                    name="reservation_create",
                    tool_call_id="c1",
                ),
                {},
            ),
        )
        yield (
            (),
            "messages",
            (
                AIMessage(content="请先在我的预约核对。"),
                {"langgraph_checkpoint_ns": "", "langgraph_node": "model"},
            ),
        )

    trace = TurnTrace(
        ctx=LabContext(
            user_id=1, username="s", name="S", role="student", today="2026-11-24"
        ),
        messages=[ChatMessage(role="user", content="约")],
        request_id="r1",
        thread_id="t1",
        model="mock",
    )

    async def collect():
        out = []
        async for item in sa.adapt_graph_stream(agen(), thread_id="t1", trace=trace):
            out.append(item)
        return out

    out = _run(collect())
    assert not any(e.get("type") == "error" for e in out)
    texts = [e.get("content") for e in out if e.get("type") == "token"]
    assert any("核对" in (t or "") for t in texts)
    assert trace.record()["tool_calls"][0]["error_code"] == "WRITE_RESULT_UNKNOWN"
