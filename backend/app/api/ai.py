"""AI 对话入口：SSE 聊天流 + L2.5 的恢复与状态查询。

本文件在整条链上的位置（第三层）：

  前端
    ↓
  chat/stream | chat/{id}/resume | chat/{id}/state   ← 本文件
    ↓
  stream_adapter / interrupts / checkpointer
    ↓
  Agent.astream / Command(resume=...)

L2.5 只在这里把「图已经停住」翻译成接口协议：
- stream：普通消息或带 resume 字段的恢复，都推 SSE
- resume：路径上带 thread_id，请求体只有 approve/reject
- state：只读查询，不造 Agent，返回 JSON
写通道 HTTP 开关默认仍关；前端真正点批准留给后续层。
"""

from __future__ import annotations

import asyncio
import json
import logging
from uuid import uuid4

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app.common.exceptions import BusinessException
from app.common.response import Response
from app.config import settings
from app.dependencies.auth import get_current_user_and_token
from app.models.user import User
from app.schemas.ai import ChatRequest, ResumeDecision, ThreadStateResponse

logger = logging.getLogger("lab_agent.api.ai")

router = APIRouter(prefix="/ai", tags=["AI相关的API"])


async def _flush_trace_safely(trace, request_id: str) -> None:
    """trace 写失败/超时只告警，绝不改已经要发出的 SSE。"""

    from harness_engineering.api_view.trace_recorder import TRACE_FLUSH_TIMEOUT

    try:
        await asyncio.wait_for(
            asyncio.shield(trace.flush()),
            timeout=TRACE_FLUSH_TIMEOUT,
        )
    except asyncio.CancelledError:
        logger.warning("trace flush cancelled request=%s", request_id)
    except TimeoutError:
        logger.warning("trace flush timeout request=%s", request_id)
    except Exception:
        logger.exception("trace flush failed request=%s", request_id)


def _sse_line(payload: dict) -> str:
    """拼一条 SSE 帧，以空行结束。给前端发送数据。"""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _error_response(
    error_code: str,
    message: str | None = None,
) -> StreamingResponse:
    """单帧 error SSE。message 只放可展示的固定提示，不放内部信息。"""

    async def event_gen():
        payload = {"type": "error", "error_code": error_code}
        if message:
            payload["message"] = message
        yield _sse_line(payload)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _placeholder_response() -> StreamingResponse:
    """
    特性开关关闭时的占位实现（与重建前行为一致）。

    StreamingResponse 先回 HTTP 头（200、text/event-stream），告诉前端开始推流。
    event_gen 再一帧一帧往管道里写 body（每条 data: {...}\\n\\n）。
    """

    async def event_gen():
        yield _sse_line(
            {
                "type": "error",
                "error_code": "AGENT_DISABLED",
            }
        )

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _stream_response(chunks) -> StreamingResponse:
    """统一包一层 SSE 响应头。stream / resume 共用。"""
    return StreamingResponse(
        chunks,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _reject_non_student(current_user: User) -> None:
    """角色门禁：admin 即使开关打开也进不来。放在特性开关之前。"""
    if current_user.role != "student":
        raise BusinessException(message="当前角色暂不支持智能助手", code=403)


def _write_http_ready() -> bool:
    """写开关和 HTTP 通道都开，才允许走恢复 / 查状态。"""
    return settings.LAB_AGENT_WRITE_ENABLED and settings.LAB_AGENT_WRITE_HTTP_ENABLED


async def _turn_response(
    *,
    current_user: User,
    token: str,
    messages,
    thread_id: str,
    resume: ResumeDecision | None,
):
    """
    一条 thread 上的一轮：普通消息或恢复。两边推出来的 SSE 形状相同。

    顺序大致是：
    1. 公开 thread_id → 内部 checkpoint_key（用户 id:thread_id）
    2. 若有存档，先看有没有还没决定的暂停
       - 普通消息碰上暂停 → PENDING_INTERRUPT / INTERRUPT_EXPIRED
       - 恢复却没有暂停 → NO_PENDING_INTERRUPT / INTERRUPT_EXPIRED
    3. 同一 key 加锁，整轮流式跑完再放；拿不到锁 → THREAD_BUSY
    4. 真正翻译图事件交给 stream_agent_reply

    """
    from datetime import datetime, timezone

    from app.utils.datetime_utils import today_str
    from harness_engineering.agent.schema import AgentUnavailable, LabContext
    from harness_engineering.api_view import get_agent_loader
    from harness_engineering.api_view.interrupts import (
        interrupt_expired,
        load_pending_interrupt,
    )
    from harness_engineering.api_view.stream_adapter import stream_agent_reply
    from harness_engineering.api_view.thread_locks import ThreadBusy, thread_turn
    from harness_engineering.api_view.trace_recorder import TurnTrace, get_trace_writer

    loader = get_agent_loader()
    # 每个请求取一次服务器日期。提示词、缓存 key、过期判断、trace 共用，避免跨午夜各取各的。
    ctx = LabContext(
        user_id=current_user.id,
        username=current_user.username,
        name=current_user.name,
        role=current_user.role,
        today=today_str(),
    )
    request_id = uuid4().hex
    # 内部 key 只进图的 config 和锁。trace / done / 返回给前端的仍是公开 thread_id。
    checkpoint_key = None
    if settings.checkpointer_enabled:
        from harness_engineering.api_view.checkpointer import checkpoint_key_for

        try:
            checkpoint_key = checkpoint_key_for(current_user.id, thread_id)
        except ValueError:
            return _error_response("INVALID_THREAD_ID")

    trace = TurnTrace(
        ctx=ctx,
        messages=messages,
        request_id=request_id,
        thread_id=thread_id,
        model=settings.LLM_MODEL,
        writer=get_trace_writer(),
    )
    # 记这一轮是普通消息还是恢复。resume 正文不进日志，只留类型和有没有附言。
    trace.mark_turn("resume" if resume is not None else "message", resume)

    async def event_gen():
        from harness_engineering.agent.rubric import (
            RubricRecorder,
            reset_rubric_recorder,
            set_rubric_recorder,
        )

        # 每请求一个 recorder；回调直接把摘要写进这一轮的 trace（须在 adapter flush 前）。
        recorder = RubricRecorder(on_event=trace.mark_rubric_event)
        rubric_token = set_rubric_recorder(recorder)
        try:
            yield _sse_line({"type": "status", "message": "正在准备…"})
            try:
                """
                之前某次 /chat/stream 跑图 → 写工具前停住 → checkpoint 里留下 __interrupt__
                这一次请求进来 → 你标的这段先读那份 checkpoint
                根据「之前停没停着」决定这次能不能继续聊 / 能不能恢复；之后再走常规流程
                pending 表示：这条会话上，当前有没有一次「已经停住、还等用户决定」的中断。

                想聊天，但还有未处理/已过期的暂停（断了） → 停
                想恢复，但没有暂停或已过期 → 停
                否则 → 接着往下运行
                """
                pending = None
                if checkpoint_key:
                    # 直接读 saver 的 pending writes，不为此造 Agent。
                    pending = await load_pending_interrupt(checkpoint_key)
                    now = datetime.now(timezone.utc)
                    expired = pending is not None and interrupt_expired(
                        pending,
                        now=now,
                        today=ctx.today,
                        ttl_seconds=settings.LAB_AGENT_INTERRUPT_TTL_SECONDS,
                    )

                    # 停着还没决定时，不能再塞普通消息；过期了也不能当成还能聊。
                    # resume 就是前端送来的恢复决定：approve / reject（以及可选的拒绝附言）。
                    if resume is None and pending is not None:
                        code = "INTERRUPT_EXPIRED" if expired else "PENDING_INTERRUPT"
                        trace.finish("error", code, code)
                        yield _sse_line({"type": "error", "error_code": code})
                        return

                    # 恢复时必须真有一次有效暂停。别人的 thread_id 对不上 key，看起来也像「没有」。
                    if resume is not None and (pending is None or expired):
                        code = "INTERRUPT_EXPIRED" if expired else "NO_PENDING_INTERRUPT"
                        trace.finish("error", code, code)
                        yield _sse_line({"type": "error", "error_code": code})
                        return

                async def _run():
                    agent = await loader.get(ctx, token)
                    yield _sse_line({"type": "status", "message": "正在思考…"})
                    from harness_engineering.agent.rubric import load_rubric

                    # 每请求读一次。配置坏了返回 None，问答照常，不把 rubric 文本写进 SSE。
                    # 跟随「图里有没有写工具」，不是 WRITE_HTTP 发布门禁。
                    # 有 rubric 也 stream：边生成边推；偶发修订可能把初稿+终稿拼在一起。
                    rubric = load_rubric(
                        write_enabled=settings.LAB_AGENT_WRITE_ENABLED
                    )
                    async for event in stream_agent_reply(
                        agent,
                        messages,
                        thread_id=thread_id,
                        checkpoint_key=checkpoint_key,
                        resume=resume,
                        token_mode="stream",
                        on_auth_expired=lambda: loader.invalidate(ctx, token),
                        trace=trace,
                        rubric=rubric,
                        today=ctx.today,
                        # 路由层已经查过一次；适配器恢复时优先用这份，避免再读一遍。
                        pending=pending,
                    ):
                        yield _sse_line(event)

                # 同一条会话串行：聊天和恢复都占这把锁，整轮流结束才放。
                if checkpoint_key:
                    # 已经有 checkpoint_key 时，跑 _run() 前先占会话锁，整轮 SSE 结束才放。
                    async with thread_turn(
                        checkpoint_key,
                        timeout=settings.LAB_AGENT_THREAD_LOCK_TIMEOUT_SECONDS,
                    ):
                        async for frame in _run():
                            yield frame
                else:
                    # 没开 checkpointer 时没有内部 key，也不需要按 thread 串行。
                    async for frame in _run():
                        yield frame
            except ThreadBusy:
                # 上一次还没推完，这次不排队挂住 HTTP。
                trace.finish("error", "THREAD_BUSY", "THREAD_BUSY")
                yield _sse_line({"type": "error", "error_code": "THREAD_BUSY"})
            except AgentUnavailable as exc:
                trace.finish("error", exc.code, exc.detail)
                logger.warning(
                    "agent unavailable user=%s request=%s code=%s detail=%s",
                    current_user.id,
                    request_id,
                    exc.code,
                    exc.detail,
                )
                await _flush_trace_safely(trace, request_id)
                yield _sse_line({"type": "error", "error_code": exc.code})
            except asyncio.CancelledError:
                trace.finish("cancelled", "CANCELLED", "客户端断开")
                raise
            except Exception:
                trace.finish("error", "AGENT_RUNTIME_ERROR", "AGENT_RUNTIME_ERROR")
                logger.exception(
                    "ai chat stream failed user=%s request=%s thread=%s",
                    current_user.id,
                    request_id,
                    thread_id,
                )
                await _flush_trace_safely(trace, request_id)
                yield _sse_line({"type": "error", "error_code": "AGENT_RUNTIME_ERROR"})
            finally:
                # 兜底：正常路径评分回调已经写进 trace；这里覆盖「有 events 但没走回调」。
                trace.mark_rubric(recorder.events)
                await _flush_trace_safely(trace, request_id)
                # 不打 summary / reject 正文 / checkpoint_key，避免把确认内容写进访问日志。
                logger.info(
                    "ai chat done user=%s request=%s outcome=%s turn=%s interrupted=%s",
                    current_user.id,
                    request_id,
                    trace.record().get("outcome"),
                    trace.record().get("turn_kind"),
                    trace.record().get("interrupted"),
                )
        finally:
            # 必须在 flush 之后 reset；异常/取消路径也要走到。
            reset_rubric_recorder(rubric_token)

    return _stream_response(event_gen())


@router.post("/chat/stream")
async def chat_stream(
    data: ChatRequest,
    auth: tuple[User, str] = Depends(get_current_user_and_token),
):
    """普通聊天流。也可以在 body 里带 resume，和专用恢复接口走同一条路径。其实更像是暂时兼容性路径。

    messages 与 resume 互斥，校验在 ChatRequest 里完成。
    没带 thread_id 时服务端签发一个；前端要跨轮恢复，必须把这个公开号存住。
    """
    current_user, token = auth
    _reject_non_student(current_user)
    # 恢复属于写路径：HTTP 通道没开时，不要让旧前端半路走进去。
    if data.resume is not None and not _write_http_ready():
        return _error_response("WRITE_CHANNEL_NOT_READY")
    # 开了写装配却没开 HTTP：只读聊天也不放行，避免图能停、页面却看不懂 interrupt。
    if settings.LAB_AGENT_WRITE_ENABLED and not settings.LAB_AGENT_WRITE_HTTP_ENABLED:
        return _error_response("WRITE_CHANNEL_NOT_READY")
    if not settings.LAB_AGENT_ENABLED:
        return _placeholder_response()
    # L3.5：写通道全开时，旧页面不能进写路径（不认识 interrupt，也不能批准/拒绝）
    if _write_http_ready() and data.client != "l3":
        return _error_response(
            "CLIENT_UPGRADE_REQUIRED",
            "页面版本过旧，请刷新后重试",
        )
    return await _turn_response(
        current_user=current_user,
        token=token,
        messages=data.messages,
        thread_id=data.thread_id or uuid4().hex,
        resume=data.resume,
    )


@router.post("/chat/{thread_id}/resume")
async def chat_resume(
    thread_id: str,
    data: ResumeDecision,
    auth: tuple[User, str] = Depends(get_current_user_and_token),
):
    """恢复一次暂停。路径上带会话号，请求体只有 approve / reject。   等前端恢复之后，应该全部交由这个接口处理

    edit 能通过请求模型，但适配器会拒绝并回 DECISION_NOT_ALLOWED；
    改参应走「拒绝 + 重新说需求 + 第二次中断」。
    """
    current_user, token = auth
    _reject_non_student(current_user)
    if not _write_http_ready():
        return _error_response("WRITE_CHANNEL_NOT_READY")
    if not settings.LAB_AGENT_ENABLED:
        return _error_response("AGENT_DISABLED")
    return await _turn_response(
        current_user=current_user,
        token=token,
        messages=[],  # 不用把旧的历史对话再贴一遍，也不用再带一句新的用户话
        thread_id=thread_id,
        resume=data,
    )


@router.get("/chat/{thread_id}/state")
async def chat_state(
    thread_id: str,
    auth: tuple[User, str] = Depends(get_current_user_and_token),
):
    """查这条会话有没有还没决定的暂停。返回 JSON，不推流、不造 Agent。

    刷新页面后前端只剩 thread_id 时靠它找回确认框。
    三种结果：
    - interrupted=false：没有待确认，可继续普通聊天
    - interrupted=true：还停着，带 summary / allowed_decisions / expires_at
    - interrupted=false 且 expired=true：曾经停过，但已过期或跨天
    """
    from datetime import datetime, timezone

    from app.utils.datetime_utils import today_str
    from harness_engineering.api_view.checkpointer import (
        CheckpointUnavailable,
        checkpoint_key_for,
    )
    from harness_engineering.api_view.interrupts import (
        interrupt_expired,
        interrupt_expires_at,
        load_pending_interrupt,
    )

    current_user, _token = auth
    _reject_non_student(current_user)
    # /state 走业务 JSON，不用 SSE error 帧；HTTP 状态仍由 BusinessException 处理成 200+code。
    if not settings.LAB_AGENT_ENABLED:
        raise BusinessException("智能助手未启用", code=409, reason_code="AGENT_DISABLED")
    if not _write_http_ready():
        raise BusinessException(
            "写操作通道未就绪", code=409, reason_code="WRITE_CHANNEL_NOT_READY"
        )
    try:
        # 身份只认 JWT。公开 thread_id 换用户会对上另一份存档，不会泄露别人的暂停。
        key = checkpoint_key_for(current_user.id, thread_id)
    except ValueError as exc:
        raise BusinessException("会话标识无效", code=422, reason_code="INVALID_THREAD_ID") from exc
    try:
        pending = await load_pending_interrupt(key)
    except CheckpointUnavailable as exc:
        raise BusinessException(
            "会话状态不可用", code=503, reason_code="CHECKPOINTER_UNAVAILABLE"
        ) from exc
    if pending is None:
        body = ThreadStateResponse(thread_id=thread_id, interrupted=False)
        return Response.success(data=body.model_dump())
    expired = interrupt_expired(
        pending,
        now=datetime.now(timezone.utc),
        today=today_str(),
        ttl_seconds=settings.LAB_AGENT_INTERRUPT_TTL_SECONDS,
    )
    if expired:
        body = ThreadStateResponse(thread_id=thread_id, interrupted=False, expired=True)
        return Response.success(data=body.model_dump())
    body = ThreadStateResponse(
        thread_id=thread_id,
        interrupted=True,
        interrupt_type=pending.interrupt_type,
        summary=pending.summary,
        allowed_decisions=list(pending.allowed_decisions),
        expires_at=interrupt_expires_at(
            pending, ttl_seconds=settings.LAB_AGENT_INTERRUPT_TTL_SECONDS
        ),
    )
    return Response.success(data=body.model_dump())
