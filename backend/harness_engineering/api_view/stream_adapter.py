"""LangChain astream_events → 前端 SSE 事件 dict。

在整条链上的位置（翻译官）：

  Agent.astream_events（框架内部事件）
        ↓
  adapt_events / stream_agent_reply   ← 本文件
        ↓
  {type: token|tool_start|done|error|...}  （不含 data: 前缀）
        ↓
  ai.py 再包成 SSE：data: {...}\\n\\n 推给前端

本文件不造 Agent、不连 MCP；只做事件形状转换 + 致命错误终止。

"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from typing import Any, Literal

from langchain_core.messages import AIMessage, HumanMessage

from app.schemas.ai import ChatMessage
from harness_engineering.api_view.trace_recorder import TurnTrace

logger = logging.getLogger("lab_agent.api_view.stream")

# 工具名 → 前端步骤条上的中文文案
_TOOL_LABELS = {
    "lab_list": "查询实验室",
    "lab_get_today": "查询今日开放",
    "training_list_mine": "查询我的培训记录",
    "task": "委派分析",
    "write_todos": "更新任务清单",
}

# 工具返回 JSON 里带这些 error_code 时，整轮 SSE 直接停（不再推 token/done）
_FATAL_AUTH = frozenset({"AUTH_REQUIRED", "AUTH_EXPIRED"})
_FATAL_UPSTREAM = frozenset({"UPSTREAM_UNAVAILABLE"})


class _StopStream(Exception):
    """适配器内部：遇到致命工具错误时跳出事件循环，改推一条 error。"""

    def __init__(self, message: str, error_code: str | None = None):
        self.message = message
        self.error_code = error_code
        super().__init__(message)


def _tool_label(name: str) -> str:
    """未知工具名则原样返回，避免前端空白。"""
    return _TOOL_LABELS.get(name, name)


def _is_main_agent_chunk(metadata: dict, main_nodes: set[str] | None) -> bool:
    """只放行主 Agent 的模型吐字；子图/子 Agent 的碎字丢掉。

    LangGraph 子图的 checkpoint_ns 常带 "|"；带了就视为非主图输出。
    """
    ns = metadata.get("langgraph_checkpoint_ns") or ""
    node = metadata.get("langgraph_node") or ""
    if "|" in ns:
        return False
    if main_nodes and node and node not in main_nodes:
        return False
    return True


def _preview_text(raw: Any, *, ok: bool = True) -> str:
    """工具结果压成短 preview，给前端步骤「完成：…」用（≤120 字）。"""
    if raw is None:
        text = ""
    elif isinstance(raw, str):
        text = raw
    else:
        try:
            text = json.dumps(raw, ensure_ascii=False)
        except TypeError:
            text = str(raw)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > 120:
        text = text[:120] + "…"
    if not text:
        text = "完成" if ok else "失败"
    if not text.startswith("："):
        text = "：" + text
    return text


def _as_text(content: Any) -> str:
    """把 message.content（str 或多模态 list）收成纯文本。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            elif isinstance(block, str):
                parts.append(block)
            else:
                parts.append(str(block))
        return "".join(parts)
    return str(content)


def _parse_tool_error(output: Any) -> tuple[bool, str | None, str]:
    """识别 MCP/http_base 抛出的 ToolError JSON。

    返回 (ok, error_code, preview_source)：
    - 普通成功文本 → ok=True
    - {"error_code": "AUTH_EXPIRED", ...} → ok=False，带上 code
    """
    text = _as_text(output)
    # ToolMessage / 适配器有时包一层 .content
    if hasattr(output, "content"):
        text = _as_text(getattr(output, "content"))
    try:
        payload = json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        return True, None, text
    if isinstance(payload, dict) and payload.get("error_code"):
        code = str(payload["error_code"])
        msg = str(payload.get("message") or code)
        return False, code, msg
    return True, None, text


def _chunk_text(chunk: Any) -> str:
    """从 on_chat_model_stream 的 chunk 里抽出增量文本。"""
    content = getattr(chunk, "content", None)
    if content is None and isinstance(chunk, dict):
        content = chunk.get("content")
    return _as_text(content)


def _final_ai_text(output: Any) -> str:
    """从图结束时的 messages 里倒着找最后一条「无 tool_calls」的 AI 正文。

    用于 stream 模式漏字时的补发，或 buffered 模式的落袋文本。
    """
    messages = None
    if isinstance(output, dict):
        messages = output.get("messages")
    elif hasattr(output, "get"):
        try:
            messages = output.get("messages")
        except Exception:
            messages = None
    if not messages:
        return ""
    for msg in reversed(list(messages)):
        if isinstance(msg, AIMessage) or getattr(msg, "type", None) == "ai":
            # 跳过带 tool_calls 的中间 AI（那是「要调工具」不是最终回答）
            tool_calls = getattr(msg, "tool_calls", None)
            if tool_calls:
                continue
            text = _as_text(getattr(msg, "content", ""))
            if text.strip():
                return text
    return ""


async def _flush_trace(trace: TurnTrace | None) -> None:
    """落盘失败不影响后续 SSE。"""
    if trace is None:
        return
    try:
        await trace.flush()
    except Exception:
        logger.warning("trace flush failed in adapter")


async def adapt_events(
    events: AsyncIterator[dict],
    *,
    thread_id: str,
    token_mode: Literal["stream", "buffered"] = "stream",
    main_nodes: set[str] | None = None,
    on_auth_expired: Callable[[], None] | None = None,
    trace: TurnTrace | None = None,    
) -> AsyncIterator[dict]:
    """把 astream_events 风格事件映射为前端 SSE dict（不含 data: 前缀）。

    token_mode:
      - stream：主 Agent 边生成边 yield token
      - buffered：先攒着，结束时一次性 yield

    on_auth_expired:
      工具返回 AUTH_* 时回调（ai.py 里通常是 loader.invalidate），
      然后本函数再 yield error 并结束（不发 done）。

    就是同一个 TurnTrace 实例：
        adapt_events 开头通过参数收到它之后，整段函数里的：
        trace.tool_start
        trace.tool_end
        trace.mark_token
        trace.finish
        _flush_trace(trace) → trace.flush()
        都在改、用这一轮对象上的账。没有中途再 TurnTrace(...) 造第二个。
    
    tool_start / tool_end / mark_token 时，主要是往同一个实例上写状态（工具名、参数预览、结果、是否吐过字），不是只读一下就丢了。
    等到 _flush_trace → flush → record()，再把这个实例里已经攒好的字段拼成一行，交给 TraceWriter 追加进文件。

    """
    emitted_token = False  # 本轮有没有推过正文；没有则最后要补发或报错
    buffered_text = ""
    final_text = ""

    try:
        async with aclosing(events) as stream:
            async for event in stream:
                if not isinstance(event, dict):
                    continue
                kind = event.get("event") or ""
                name = event.get("name") or ""
                data = event.get("data") or {}
                metadata = event.get("metadata") or {}
                run_id = str(event.get("run_id") or "")

                # ---- 工具开始：步骤条「开始：查询…」+ 参数预览 ----
                if kind == "on_tool_start":
                    inp = data.get("input")
                    if trace is not None:
                        trace.tool_start(name, run_id, inp)
                    try:
                        args_preview = json.dumps(inp, ensure_ascii=False)[:300]
                    except TypeError:
                        args_preview = str(inp)[:300]
                    label = _tool_label(name)
                    yield {
                        "type": "tool_start",
                        "name": name,
                        "label": label,
                        "tool_call_id": run_id,
                    }
                    yield {
                        "type": "tool_args",
                        "name": name,
                        "tool_call_id": run_id,
                        "args_preview": args_preview,
                    }
                    continue

                # ---- 工具结束：结果预览；致命错误则停流 ----
                if kind == "on_tool_end":
                    output = data.get("output")
                    ok, error_code, src = _parse_tool_error(output)
                    if trace is not None:
                        trace.tool_end(
                            name,
                            run_id,
                            ok=ok,
                            error_code=error_code,
                            result=src,
                        )
                    preview = _preview_text(src, ok=ok)
                    label = _tool_label(name)
                    result: dict[str, Any] = {
                        "type": "tool_result",
                        "name": name,
                        "tool_call_id": run_id,
                        "ok": ok,
                        "preview": preview,
                    }
                    if error_code:
                        result["error_code"] = error_code
                    yield result
                    yield {
                        "type": "tool_end",
                        "name": name,
                        "label": label,
                        "tool_call_id": run_id,
                        "preview": preview,
                    }
                    if error_code in _FATAL_AUTH:
                        if on_auth_expired:
                            on_auth_expired()
                        raise _StopStream("登录已失效，请重新登录", error_code)
                    if error_code in _FATAL_UPSTREAM:
                        raise _StopStream(
                            "实验室服务暂不可用，请稍后重试", error_code
                        )
                    continue

                # ---- 模型增量吐字：只收主 Agent ----
                if kind == "on_chat_model_stream":
                    if not _is_main_agent_chunk(metadata, main_nodes):
                        continue
                    chunk = data.get("chunk")
                    text = _chunk_text(chunk)
                    if not text:
                        continue
                    if token_mode == "stream":
                        emitted_token = True
                        if trace is not None:
                            trace.mark_token()
                        yield {"type": "token", "content": text}
                    else:
                        buffered_text += text
                    continue

                # ---- 链/图结束：记下最终 AI 正文，备补发 ----
                if kind == "on_chain_end":
                    # 子图结束忽略
                    if "|" in (metadata.get("langgraph_checkpoint_ns") or ""):
                        continue
                    text = _final_ai_text(data.get("output"))
                    if text:
                        final_text = text
                    continue

        # 正常走完事件流：按模式补发正文，再 done
        if token_mode == "buffered":
            text = buffered_text or final_text
            if text:
                emitted_token = True
                if trace is not None:
                    trace.mark_token()
                yield {"type": "token", "content": text}

        elif not emitted_token and final_text:
            # stream 模式可能一帧都没推到，用最终 messages 补一条
            emitted_token = True
            if trace is not None:
                trace.mark_token()
            yield {"type": "token", "content": final_text}

        if not emitted_token:
            if trace is not None:
                trace.finish("error", "EMPTY_ANSWER", "未能生成回答，请换个问法。")
            await _flush_trace(trace)  # 触发落盘的相关内容
            yield {
                "type": "error",
                "error_code": "EMPTY_ANSWER",
                "message": "未能生成回答，请换个问法。",
            }
            return

        if trace is not None:
            trace.finish("success")
        await _flush_trace(trace)
        yield {"type": "done", "thread_id": thread_id}


    except _StopStream as stop:
        # 致命错误：先落 trace，再只推 error（不推 done）
        if trace is not None:
            trace.finish("error", stop.error_code, stop.message)
        await _flush_trace(trace)
        payload: dict[str, Any] = {"type": "error", "message": stop.message}
        if stop.error_code:
            payload["error_code"] = stop.error_code
        yield payload
        return
        
    except asyncio.CancelledError:
        if trace is not None:
            trace.finish("cancelled", "CANCELLED", "客户端断开")
        raise


def _to_lc_messages(messages: list[ChatMessage]) -> list:
    """前端 ChatMessage → LangChain HumanMessage / AIMessage。"""
    out = []
    for msg in messages:
        if msg.role == "user":
            out.append(HumanMessage(content=msg.content))
        else:
            out.append(AIMessage(content=msg.content))
    return out


async def stream_agent_reply(
    agent: Any,
    messages: list[ChatMessage],
    *,
    thread_id: str,
    token_mode: Literal["stream", "buffered"] = "stream",
    main_nodes: set[str] | None = None,
    on_auth_expired: Callable[[], None] | None = None,
    trace: TurnTrace | None = None,
) -> AsyncIterator[dict]:
    """给 ai.py 用的入口：跑 Agent 流 → adapt_events → 逐个 yield 前端事件。

    ai.py 侧再：
        async for event in stream_agent_reply(...):
            yield f"data: {json.dumps(event)}\\n\\n"
    """
    inputs = {"messages": _to_lc_messages(messages)}
    events = agent.astream_events(inputs, version="v2")  

    # 返回一个异步迭代器，每个元素是一个事件字典，事件字典包含type、name、data、metadata、run_id等字段
    async for item in adapt_events(
        events,
        thread_id=thread_id,
        token_mode=token_mode,
        main_nodes=main_nodes,
        on_auth_expired=on_auth_expired,
        trace=trace,
    ):
        yield item
