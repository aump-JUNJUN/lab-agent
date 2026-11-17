"""LangChain astream_events → 前端 SSE 事件 dict。"""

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

logger = logging.getLogger("lab_agent.api_view.stream")

_TOOL_LABELS = {
    "lab_list": "查询实验室",
    "lab_get_today": "查询今日开放",
    "task": "委派分析",
    "write_todos": "更新任务清单",
}

_FATAL_AUTH = frozenset({"AUTH_REQUIRED", "AUTH_EXPIRED"})
_FATAL_UPSTREAM = frozenset({"UPSTREAM_UNAVAILABLE"})


class _StopStream(Exception):
    def __init__(self, message: str, error_code: str | None = None):
        self.message = message
        self.error_code = error_code
        super().__init__(message)


def _tool_label(name: str) -> str:
    return _TOOL_LABELS.get(name, name)


def _is_main_agent_chunk(metadata: dict, main_nodes: set[str] | None) -> bool:
    ns = metadata.get("langgraph_checkpoint_ns") or ""
    node = metadata.get("langgraph_node") or ""
    if "|" in ns:
        return False
    if main_nodes and node and node not in main_nodes:
        return False
    return True


def _preview_text(raw: Any, *, ok: bool = True) -> str:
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
    """返回 (ok, error_code, preview_source)."""
    text = _as_text(output)
    # ToolMessage / 适配器有时包一层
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
    content = getattr(chunk, "content", None)
    if content is None and isinstance(chunk, dict):
        content = chunk.get("content")
    return _as_text(content)


def _final_ai_text(output: Any) -> str:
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
            # 跳过带 tool_calls 的中间 AI
            tool_calls = getattr(msg, "tool_calls", None)
            if tool_calls:
                continue
            text = _as_text(getattr(msg, "content", ""))
            if text.strip():
                return text
    return ""


async def adapt_events(
    events: AsyncIterator[dict],
    *,
    thread_id: str,
    token_mode: Literal["stream", "buffered"] = "stream",
    main_nodes: set[str] | None = None,
    on_auth_expired: Callable[[], None] | None = None,
) -> AsyncIterator[dict]:
    """把 astream_events 风格事件映射为前端 SSE dict（不含 data: 前缀）。"""
    emitted_token = False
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

                if kind == "on_tool_start":
                    inp = data.get("input")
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

                if kind == "on_tool_end":
                    output = data.get("output")
                    ok, error_code, src = _parse_tool_error(output)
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

                if kind == "on_chat_model_stream":
                    if not _is_main_agent_chunk(metadata, main_nodes):
                        continue
                    chunk = data.get("chunk")
                    text = _chunk_text(chunk)
                    if not text:
                        continue
                    if token_mode == "stream":
                        emitted_token = True
                        yield {"type": "token", "content": text}
                    else:
                        buffered_text += text
                    continue

                if kind == "on_chain_end":
                    # 根图结束时常带最终 messages
                    if "|" in (metadata.get("langgraph_checkpoint_ns") or ""):
                        continue
                    text = _final_ai_text(data.get("output"))
                    if text:
                        final_text = text
                    continue

        # 正常走完：补发 / 缓冲 / 空回答
        if token_mode == "buffered":
            text = buffered_text or final_text
            if text:
                emitted_token = True
                yield {"type": "token", "content": text}
        elif not emitted_token and final_text:
            emitted_token = True
            yield {"type": "token", "content": final_text}

        if not emitted_token:
            yield {
                "type": "error",
                "message": "未能生成回答，请换个问法。",
            }
            return

        yield {"type": "done", "thread_id": thread_id}

    except _StopStream as stop:
        payload: dict[str, Any] = {"type": "error", "message": stop.message}
        if stop.error_code:
            payload["error_code"] = stop.error_code
        yield payload
        return
    except asyncio.CancelledError:
        raise


def _to_lc_messages(messages: list[ChatMessage]) -> list:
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
) -> AsyncIterator[dict]:
    """调用 agent.astream_events，再经 adapt_events 映射。"""
    inputs = {"messages": _to_lc_messages(messages)}
    events = agent.astream_events(inputs, version="v2")
    async for item in adapt_events(
        events,
        thread_id=thread_id,
        token_mode=token_mode,
        main_nodes=main_nodes,
        on_auth_expired=on_auth_expired,
    ):
        yield item
