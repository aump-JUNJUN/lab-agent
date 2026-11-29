"""图流 astream(messages+values) → 前端 SSE 事件 dict。

在整条链上的位置（翻译官）：

  Agent.astream(stream_mode=["messages", "values"], subgraphs=True)
        ↓
  stream_agent_reply → adapt_graph_stream   ← 本文件
        ↓
  {type: token|tool_start|phase|todo_update|done|error|...}  （不含 data: 前缀）
        ↓
  ai.py 再包成 SSE：data: {...}\\n\\n 推给前端

本文件不造 Agent、不连 MCP；只做事件形状转换 + 致命错误终止。


第一层（构建）：造机器（定义 State、节点、工具、挂载 Checkpointer）。
第二层（运行）：开机器（astream 产出原始 chunk）。
翻译官（防腐层）：把机器的“方言”翻译成“普通话”（adapt_graph_stream）。
第三层（接口）：把“普通话”包装成“快递包裹”（ai.py 包装成 SSE）。
第四层（前端）：拆包裹，展示给用户。

进程
├── saver（1）← 所有 Agent 编译时塞同一个
└── AgentLoader（1）
      └── Agent A / B / C …（按 user+day+token 缓存）
            └── 跑的时候用 config.thread_id 指向不同存档
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any, Literal

from langchain_core.messages import AIMessage, HumanMessage

from app.config import settings
from app.schemas.ai import ChatMessage
from harness_engineering.api_view.harness_frames import (
    HarnessCursor,
    frames_from_values,
    namespace_is_subgraph,
    todos_signature,
    unpack_stream_item,
)
from harness_engineering.api_view.trace_recorder import TurnTrace

logger = logging.getLogger("lab_agent.api_view.stream")

# 工具名 → 前端步骤条上的中文文案。
# 11 个只读 + 4 个写 + task/write_todos 都要有标签。写工具本层只补文案，不改中断事件。
_TOOL_LABELS = {
    "lab_list": "查询实验室",
    "lab_get_today": "查询今日开放",
    "lab_get_detail": "查询实验室详情",
    "lab_get_open_status": "查询开放状态",
    "lab_get_weekly_schedule": "查询周作息",
    "equipment_list": "查询设备",
    "reservation_check_availability": "查询可约情况",
    "search_lab_docs": "检索知识库",
    "training_list_mine": "查询我的培训记录",
    "reservation_list_mine": "查询我的预约",
    "reservation_no_show_status": "查询爽约状态",
    "reservation_create": "创建预约",
    "reservation_cancel": "取消预约",
    "reservation_check_in": "预约签到",
    "reservation_check_out": "预约签退",
    "task": "委派分析",
    "write_todos": "更新任务清单",
}


# 工具返回 JSON 里带这些 error_code 时，整轮 SSE 直接停（不再推 token/done）
_FATAL_AUTH = frozenset({"AUTH_REQUIRED", "AUTH_EXPIRED"})
_FATAL_UPSTREAM = frozenset({"UPSTREAM_UNAVAILABLE"})


class _StopStream(Exception):
    """适配器内部：遇到致命工具错误时跳出事件循环，改推一条 error。

    SSE 只带 error_code。detail 是工具 JSON 里的短原因，只进 trace。
    """

    def __init__(self, error_code: str, detail: str = ""):
        self.error_code = error_code
        self.detail = detail or error_code
        super().__init__(self.detail)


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


def _is_rubric_message(message: Any, metadata: dict | None = None) -> bool:
    """评分消息不进前端。靠 lc_source 或节点名识别。"""
    kwargs = getattr(message, "additional_kwargs", None) or {}
    if isinstance(kwargs, dict) and kwargs.get("lc_source") == "rubric_grader":
        return True
    node = ""
    if isinstance(metadata, dict):
        node = str(metadata.get("langgraph_node") or "")
    return "rubric" in node.lower()


def _final_ai_text(output: Any, *, start: int = 0) -> str:
    """从图结束时的 messages 里倒着找最后一条「无 tool_calls」的 AI 正文。

    用于 stream 模式漏字时的补发，或 buffered 模式的落袋文本。
    start 是上一轮已经存在的消息条数。只在它后面找，避免把旧回答当本轮兜底。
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
    for msg in reversed(list(messages)[start:]):
        if isinstance(msg, AIMessage) or getattr(msg, "type", None) == "ai":
            if _is_rubric_message(msg):
                continue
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


def _split_message_chunk(chunk: Any) -> tuple[Any, dict]:
    """messages 模式的 chunk 一般是 (message, metadata)。"""
    if isinstance(chunk, tuple) and len(chunk) == 2:
        message, metadata = chunk
        return message, metadata if isinstance(metadata, dict) else {}
    return chunk, {}


def _as_args_dict(raw: Any) -> dict | None:
    """完整参数才返回 dict；分片未拼完返回 None。"""
    if isinstance(raw, dict):
        return raw
    if raw is None:
        return {}
    text = str(raw).strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else {}


@dataclass
class _ToolCallArgBuffer:
    """合并 tool_call_chunks。第一片有 id/name 时空参数；后续片只有 args 碎片。"""

    by_key: dict[tuple, dict] = field(default_factory=dict)
    started: set[str] = field(default_factory=set)
    args_done: set[str] = field(default_factory=set)

    def _slot(self, message: Any, index: int, piece: dict) -> dict:
        """按 (message.id, index) 分槽。message.id 缺失时退回 index；call id 变化时清旧 parts。"""
        message_id = str(getattr(message, "id", "") or "")
        key = (message_id, index) if message_id else ("", index)
        slot = self.by_key.setdefault(key, {"id": "", "name": "", "parts": []})
        call_id = str(piece.get("id") or "")
        if call_id and slot["id"] and call_id != slot["id"]:
            slot.update({"id": "", "name": "", "parts": []})
        return slot

    def ingest(self, message: Any) -> list[dict]:
        """产出 {phase, id, name, args}。phase=start 先发步骤条；phase=args 在参数完整后发。

        流式消息常同时带空的 tool_calls 和 tool_call_chunks。有分片时只走分片合并，
        否则会在第一片就用空 args 把 call_id 标成已发。
        """
        events: list[dict] = []
        pieces = [
            piece
            for piece in (getattr(message, "tool_call_chunks", None) or [])
            if isinstance(piece, dict)
        ]
        if not pieces:
            complete = [
                call
                for call in (getattr(message, "tool_calls", None) or [])
                if isinstance(call, dict)
            ]
            for call in complete:
                call_id = str(call.get("id") or "")
                name = str(call.get("name") or "")
                if not call_id or not name:
                    continue
                args = _as_args_dict(call.get("args"))
                if args is None:
                    args = {}
                if call_id not in self.started:
                    self.started.add(call_id)
                    events.append({"phase": "start", "id": call_id, "name": name, "args": args})
                if call_id not in self.args_done:
                    self.args_done.add(call_id)
                    events.append({"phase": "args", "id": call_id, "name": name, "args": args})
            return events

        for piece in pieces:
            if not isinstance(piece, dict):
                continue
            try:
                index = int(piece.get("index") or 0)
            except (TypeError, ValueError):
                index = 0
            slot = self._slot(message, index, piece)
            if piece.get("id"):
                slot["id"] = str(piece["id"])
            if piece.get("name"):
                slot["name"] = str(piece["name"])
            fragment = piece.get("args")
            if isinstance(fragment, dict):
                slot["parts"] = [json.dumps(fragment, ensure_ascii=False)]
            elif fragment:
                slot["parts"].append(str(fragment))

            call_id = str(slot["id"] or "")
            name = str(slot["name"] or "")
            if call_id and name and call_id not in self.started:
                self.started.add(call_id)
                events.append({"phase": "start", "id": call_id, "name": name, "args": {}})

            if not call_id or not name or call_id in self.args_done:
                continue
            joined = "".join(slot["parts"])
            # 还没有任何参数碎片时不要当成完整 {}；否则第一片空 args 会提前 args_done。
            if not joined:
                continue
            args = _as_args_dict(joined)
            if args is None:
                continue
            self.args_done.add(call_id)
            events.append({"phase": "args", "id": call_id, "name": name, "args": args})
        return events

# _is_tool_message 为真时，这条是工具返回。结果预览从这里取，所以会吐出 完成：查询今日开放 和后面的 输出结果。
def _is_tool_message(message: Any) -> bool:
    return getattr(message, "type", None) == "tool" or message.__class__.__name__ == "ToolMessage"


# _is_ai_message 为真时，这条是模型消息。正文从这里取，模型要调用的工具也从这里取，所以会吐出 开始：委派分析、开始：查询实验室。
def _is_ai_message(message: Any) -> bool:
    return isinstance(message, AIMessage) or getattr(message, "type", None) == "ai"


@dataclass(frozen=True)
class _Baseline:
    """本轮开始前 checkpoint 里已经有的状态。空基线等价于 L1。"""

    exists: bool = False
    message_count: int = 0
    phase: str | None = None
    todos: tuple[dict, ...] = ()
    interrupted: bool = False
    interrupt: Any = None


def _parse_snapshot_ts(raw: Any):
    from harness_engineering.api_view.interrupts import parse_checkpoint_ts

    return parse_checkpoint_ts(raw)


async def _load_baseline(agent: Any, config: dict) -> _Baseline:
    """读合并后的图状态。失败不退回全量输入，避免把「没读到」当成「没有历史」。"""
    from harness_engineering.api_view.checkpointer import CheckpointUnavailable
    from harness_engineering.api_view.interrupts import normalize_interrupts

    try:
        snapshot = await agent.aget_state(config)
    except Exception as exc:
        raise CheckpointUnavailable("读取会话状态失败") from exc

    values = getattr(snapshot, "values", None) or {}
    if not isinstance(values, dict):
        values = {}
    interrupts = getattr(snapshot, "interrupts", ()) or ()
    created_at = _parse_snapshot_ts(getattr(snapshot, "created_at", None))
    normalized = normalize_interrupts(
        list(interrupts),
        messages=values.get("messages") or (),
        created_at=created_at,
    )
    if not values and normalized is None:
        return _Baseline()

    messages = values.get("messages") or []
    phase = values.get("phase")
    todos = values.get("todos")
    return _Baseline(
        exists=bool(values) or normalized is not None,
        message_count=len(messages),
        phase=phase if isinstance(phase, str) else None,
        todos=tuple(todos) if isinstance(todos, list) else (),
        interrupted=normalized is not None,
        interrupt=normalized,
    )


async def adapt_graph_stream(
    stream: AsyncIterator[Any],
    *,
    thread_id: str,
    baseline: _Baseline | None = None,
    token_mode: Literal["stream", "buffered"] = "stream",
    main_nodes: set[str] | None = None,
    on_auth_expired: Callable[[], None] | None = None,
    trace: TurnTrace | None = None,
    rubric: str | None = None,
) -> AsyncIterator[dict]:
    """把 astream(messages+values) 映射成前端 SSE dict（不含 data: 前缀）。将机器语言→人类语言

    入参 stream 的每一项先拆成 (namespace, mode, chunk)：
      - values：整份 state。主图用来推 phase / todo_update，并记住最终正文备补发。
      - messages：一条模型消息或工具消息。正文变 token；工具调用变 tool_start / tool_end。

    子图（namespace 非空）：
      - 丢掉 phase / todos，避免子 Agent 把主阶段打乱。
      - 丢掉模型正文，不当成用户看到的回答。
      - 工具步骤仍推。「查询实验室」来自子图里的 lab_list，不是主图。

    token_mode:
      - stream：主 Agent 边生成边 yield token
      - buffered：先攒着，结束时一次性 yield

    on_auth_expired:
      工具返回 AUTH_* 时回调（ai.py 里通常是 loader.invalidate），
      然后本函数再 yield error 并结束（不发 done）。

    trace 是 ai.py 传来的同一个 TurnTrace。tool_start / tool_end / mark_token / finish
    都写在这一份上，最后 _flush_trace 落盘。trace 为 None 时跳过记账，SSE 照常推。
    """
    base = baseline or _Baseline()
    # 用上一轮的 phase / todos 播种。values 流会先带出旧状态，游标相同就不重发。
    cursor = HarnessCursor(
        last_phase=base.phase,
        last_todos_sig=todos_signature(base.todos),
    )
    emitted_token = False  # 本轮有没有推过正文；没有则最后要补发或报 EMPTY_ANSWER
    buffered_text = ""
    final_text = ""
    emitted_text = ""
    interrupted = False
    seen_interrupt_ids: set[str] = set()
    write_events: list[dict] = []
    tool_buf = _ToolCallArgBuffer()  # 分片参数拼完整后再发 tool_args

    try:
        async with aclosing(stream) as events:
            async for raw in events:
                namespace, mode, chunk = unpack_stream_item(raw)

                # values：整份 state。先看有没有 __interrupt__；没有再走 phase/todo/正文。
                if mode == "values":
                    if isinstance(chunk, dict):
                        from harness_engineering.api_view.interrupts import (
                            fresh_interrupts,
                            interrupt_items_from_chunk,
                            normalize_interrupts,
                        )

                        # —— L2.5：图在写入前停住时，values 里会带 __interrupt__ ——
                        # 目标事件顺序：已有正文 → 确认摘要 token → interrupt →（循环外）done
                        # 父图/子图可能各推一帧，用 Interrupt.id 去重，本轮只认第一次。
                        fresh = fresh_interrupts(
                            interrupt_items_from_chunk(chunk), seen_interrupt_ids
                        )
                        if fresh:
                            # 同一轮已经发过 interrupt 就忽略后续，避免重复确认卡。
                            if interrupted:
                                logger.warning(
                                    "extra interrupt ignored thread=%s", thread_id
                                )
                                continue

                            # 收成对外形态：摘要、允许的决定等；不把框架原始 payload 甩给前端。
                            normalized = normalize_interrupts(
                                fresh, messages=chunk.get("messages") or ()
                            )
                            if normalized is not None:
                                # buffered 模式正文还攒着：中断前必须先吐出去，否则旧前端只看到卡死。
                                if token_mode == "buffered" and buffered_text:
                                    emitted_text += buffered_text
                                    emitted_token = True
                                    if trace is not None:
                                        trace.mark_token()
                                    yield {"type": "token", "content": buffered_text}
                                    buffered_text = ""

                                # 摘要再当一条 token：旧前端不认 interrupt，至少能看见核对文案。
                                # 若前面已经流过相同开头，就不再重复发。
                                summary = normalized.summary
                                head = summary.strip()[:60]
                                if summary and head and head not in emitted_text:
                                    emitted_text += summary
                                    emitted_token = True
                                    if trace is not None:
                                        trace.mark_token()
                                    yield {"type": "token", "content": summary}
                                if trace is not None:
                                    trace.mark_interrupt(
                                        normalized.interrupt_type,
                                        list(normalized.allowed_decisions),
                                    )
                                interrupted = True

                                # 真正的确认帧；前端有确认卡时靠这个画按钮。
                                yield normalized.to_frame()
                            # 本条 values 已按中断处理完，不再当普通 phase/todo 往下走。
                            continue
                    # 无中断：子图 values 丢掉；主图推 phase/todo，并记下最终正文备补发。
                    if namespace_is_subgraph(namespace):
                        continue
                    if isinstance(chunk, dict):
                        text = _final_ai_text(chunk, start=base.message_count)
                        if text:
                            final_text = text
                    for frame in frames_from_values(chunk, cursor):
                        yield frame
                    continue

                if mode != "messages":
                    continue

                message, metadata = _split_message_chunk(chunk)
                subgraph = namespace_is_subgraph(namespace)

                """
                图在流式输出时，主模型的回答、工具调用，以及评分模型的反馈，都会变成一条条 messages 事件。评分相关消息通常带 lc_source=rubric_grader，或者节点名里带 rubric。

                _is_rubric_message 认出这类消息后，这里直接 continue，后面把正文变成 token、把工具调用变成步骤条的逻辑都不会跑到它。所以用户看不到「哪条标准没过」这类评分草稿，只能看到业务工具步骤和最终回答。

                """
                
                # 评分草稿和反馈不进步骤条，也不进正文。
                if _is_rubric_message(message, metadata):
                    continue


                # 正文只收主图。子图模型字（子助手自己的推理）不进 token。
                if _is_ai_message(message):
                    if not subgraph and _is_main_agent_chunk(metadata, main_nodes):
                        text = _chunk_text(message)
                        if text:
                            if token_mode == "stream":
                                emitted_token = True
                                emitted_text += text
                                if trace is not None:
                                    trace.mark_token()
                                yield {"type": "token", "content": text}
                            else:
                                buffered_text += text

                    # 工具调用：task →「委派分析」，lab_list →「查询实验室」。主图和子图都走这里。
                    # 分片时先 start（空参数），参数拼完整后再发 tool_args；完整 tool_calls 则一次发齐。
                    for call in tool_buf.ingest(message):
                        call_id = str(call["id"])
                        name = str(call["name"])
                        args = call.get("args") if isinstance(call.get("args"), dict) else {}
                        if call["phase"] == "start":
                            if trace is not None:
                                trace.tool_start(name, call_id, args)
                            yield {
                                "type": "tool_start",
                                "name": name,
                                "label": _tool_label(name),
                                "tool_call_id": call_id,
                            }
                            continue
                        try:
                            args_preview = json.dumps(args, ensure_ascii=False)[:300]
                        except TypeError:
                            args_preview = str(args)[:300]
                        tool_args = {
                            "type": "tool_args",
                            "name": name,
                            "tool_call_id": call_id,
                            "args_preview": args_preview,
                        }
                        if name == "task":
                            subagent_type = str(args.get("subagent_type") or "")
                            if subagent_type:
                                tool_args["subagent_type"] = subagent_type
                        yield tool_args


                # 工具返回：短 preview 进步骤条。AUTH_* / 上游不可用立刻停流，不再推 token 和 done。
                if _is_tool_message(message):
                    name = str(getattr(message, "name", None) or "tool")
                    call_id = str(getattr(message, "tool_call_id", None) or "")
                    output = getattr(message, "content", message)
                    ok, error_code, src = _parse_tool_error(output)
                    if trace is not None:
                        trace.tool_end(
                            name,
                            call_id,
                            ok=ok,
                            error_code=error_code,
                            result=src,
                        )
                    preview = _preview_text(src, ok=ok)
                    label = _tool_label(name)
                    result: dict[str, Any] = {
                        "type": "tool_result",
                        "name": name,
                        "tool_call_id": call_id,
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
                        "tool_call_id": call_id,
                        "preview": preview,
                    }
                    from harness_engineering.agent.tool_contract import WRITE_TOOLS

                    if name in WRITE_TOOLS:
                        # 兜底文案要读 id/status_text/message；尽量留 dict，不要只留预览字符串。
                        write_src: Any = src
                        raw = _as_text(getattr(message, "content", message))
                        try:
                            parsed = json.loads(raw)
                        except (TypeError, ValueError, json.JSONDecodeError):
                            parsed = None
                        if isinstance(parsed, dict):
                            write_src = parsed
                        elif not ok and isinstance(src, str):
                            write_src = {"message": src, "error_code": error_code}
                        write_events.append(
                            {
                                "name": name,
                                "ok": ok,
                                "error_code": error_code,
                                "src": write_src,
                            }
                        )
                    if error_code in _FATAL_AUTH:
                        if on_auth_expired:
                            on_auth_expired()
                        raise _StopStream(error_code, src)
                    if error_code in _FATAL_UPSTREAM:
                        raise _StopStream(error_code, src)

        # 正常走完：buffered 一次性吐正文；stream 若一帧都没推到，用 values 里记下的最终正文补一条。
        if token_mode == "buffered":
            # 有 rubric 时优先最后一条最终回答，避免草稿和修订拼在一起。
            text = (final_text or buffered_text) if rubric else (buffered_text or final_text)
            if text and not interrupted:
                emitted_token = True
                emitted_text += text
                if trace is not None:
                    trace.mark_token()
                yield {"type": "token", "content": text}
        elif not emitted_token and final_text and not interrupted:
            emitted_token = True
            emitted_text += final_text
            if trace is not None:
                trace.mark_token()
            yield {"type": "token", "content": final_text}

        if interrupted:
            if trace is not None:
                trace.finish("interrupted")
            await _flush_trace(trace)
            yield {"type": "done", "thread_id": thread_id, "interrupted": True}
            return

        if not emitted_token:
            from harness_engineering.api_view.interrupts import write_fallback_text

            fallback = write_fallback_text(write_events)
            if fallback:
                emitted_token = True
                if trace is not None:
                    trace.mark_token()
                    trace.mark_write_fallback()
                yield {"type": "token", "content": fallback}

        # 仍然没有任何正文：整轮算没答上，只推 EMPTY_ANSWER，不推 done。
        if not emitted_token:
            if trace is not None:
                trace.finish("error", "EMPTY_ANSWER", "EMPTY_ANSWER")
            await _flush_trace(trace)
            yield {"type": "error", "error_code": "EMPTY_ANSWER"}
            return

        if trace is not None:
            trace.finish("success")
        await _flush_trace(trace)
        yield {"type": "done", "thread_id": thread_id, "interrupted": False}

    except _StopStream as stop:
        # 致命工具错误：先落 trace，再只推 error（不推 done）
        if trace is not None:
            trace.finish("error", stop.error_code, stop.detail)
        await _flush_trace(trace)
        yield {"type": "error", "error_code": stop.error_code}
        return

    except asyncio.CancelledError:
        # 客户端断开。记取消后把异常继续抛出，让上层结束响应。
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
    checkpoint_key: str | None = None,
    resume: Any = None,
    token_mode: Literal["stream", "buffered"] = "stream",
    main_nodes: set[str] | None = None,
    on_auth_expired: Callable[[], None] | None = None,
    trace: TurnTrace | None = None,
    rubric: str | None = None,
    today: str | None = None,
    pending: Any = None,
) -> AsyncIterator[dict]:
    """给 ai.py 用的入口：一次 astream(messages+values) → 前端事件。

    ai.py 侧再：
        async for event in stream_agent_reply(...):
            yield f"data: {json.dumps(event)}\\n\\n"

    checkpoint_key 是内部 key。没有它就不写 configurable，LangGraph 不持久化，输入仍是全量消息。
    有 TurnTrace 时仍把 metadata / tags 放进 astream 的 config，供 LangSmith 过滤。
    """
    # 只给 aget_state 用，避免把 metadata 传给 checkpointer 接口。
    state_config = (
        {"configurable": {"thread_id": checkpoint_key}}
        if checkpoint_key
        else None
    )

    run_config: dict[str, Any] = {}
    if state_config is not None:
        run_config.update(state_config)
    if trace is not None:
        meta = trace.run_metadata()
        run_config["metadata"] = meta
        run_config["tags"] = ["lab-agent", meta.get("turn_kind", "message")]
        run_config["run_name"] = f"turn:{meta.get('turn_kind', 'message')}"

    baseline = (
        await _load_baseline(agent, state_config)
        if state_config is not None
        else _Baseline()
    )
    # 有历史只追加最后一条，避免全量消息在 checkpoint 后面再贴一遍。
    # 没有历史仍发全量：旧前端不回传 thread_id，每轮都是新 thread。
    """
    再次校验的内容：

    1. 有没有 checkpointer / state_config
    state_config is None → CHECKPOINTER_UNAVAILABLE
    没有存档配置就无法从断点恢复。

    2. 有没有待确认的暂停
    优先用 baseline.interrupt，否则用路由传来的 pending。
    都没有 → NO_PENDING_INTERRUPT。

    3. 暂停过没过期
    interrupt_expired(...)
    过期 → INTERRUPT_EXPIRED。

    4. 这个决定允不允许
    resume.type == "edit" → 不行
    或 type 不在 pending.allowed_decisions 里 → 不行
    → DECISION_NOT_ALLOWED
    """
    if resume is not None:
        from datetime import datetime, timezone

        from app.utils.datetime_utils import today_str
        from harness_engineering.api_view.interrupts import (
            interrupt_expired,
            to_langgraph_resume,
        )

        def _stop(code: str):
            if trace is not None:
                trace.finish("error", code, code)
            return {"type": "error", "error_code": code}

        if state_config is None:
            yield _stop("CHECKPOINTER_UNAVAILABLE")
            return
        held = baseline.interrupt if baseline.interrupted else pending
        if held is None:
            yield _stop("NO_PENDING_INTERRUPT")
            return
        pending = held
        if interrupt_expired(
            pending,
            now=datetime.now(timezone.utc),
            today=today or today_str(),
            ttl_seconds=settings.LAB_AGENT_INTERRUPT_TTL_SECONDS,
        ):
            yield _stop("INTERRUPT_EXPIRED")
            return
        if resume.type == "edit" or resume.type not in pending.allowed_decisions:
            yield _stop("DECISION_NOT_ALLOWED")
            return


        from langgraph.types import Command
        inputs = Command(
            resume=to_langgraph_resume(
                resume,
                mode=pending.mode,
                interrupt_id=pending.interrupt_id,
                action_count=pending.action_count,
            )
        )
    else:
        if baseline.interrupted:
            if trace is not None:
                trace.finish("error", "PENDING_INTERRUPT", "PENDING_INTERRUPT")
            yield {"type": "error", "error_code": "PENDING_INTERRUPT"}
            return
        input_messages = messages[-1:] if baseline.exists else messages
        inputs = {"messages": _to_lc_messages(input_messages)}
        if rubric:
            inputs["rubric"] = rubric
    astream_kwargs: dict[str, Any] = {
        "stream_mode": ["messages", "values"],
        "subgraphs": True,
    }
    # 空 dict 不传：没存档也没 trace 时，假 Agent 仍只看到原来的参数。
    if run_config:
        astream_kwargs["config"] = run_config


    graph_stream = agent.astream(inputs, **astream_kwargs)  #这仅仅是一种输出方式内容
    async for item in adapt_graph_stream(
        graph_stream,
        thread_id=thread_id,
        baseline=baseline,
        token_mode=token_mode,
        main_nodes=main_nodes,
        on_auth_expired=on_auth_expired,
        trace=trace,
        rubric=rubric,
    ):
        yield item




    
