"""AI 对话 SSE 入口。"""

from __future__ import annotations

import asyncio
import json
import logging
from uuid import uuid4

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app.common.exceptions import BusinessException
from app.config import settings
from app.dependencies.auth import get_current_user_and_token
from app.models.user import User
from app.schemas.ai import ChatRequest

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
    """拼一条 SSE 帧，以空行结束。给前端发送数据"""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"   


def _error_response(error_code: str) -> StreamingResponse:
    """单帧 error SSE。结构和占位响应一样，只换 error_code。"""

    async def event_gen():
        yield _sse_line({"type": "error", "error_code": error_code})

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

    FastAPI的StreamingResponse：
    StreamingResponse(...)
    先回 HTTP 响应头：状态 200、Content-Type: text/event-stream 等。告诉浏览器/前端：「我开始推流了，你别等整包 JSON。」 这个StreamingResponse本身不负责每一帧写什么内容，只负责「建立一个可流式写出的管道」。
    它本身不负责每一帧写什么内容，只负责「建立一个可流式写出的管道」。

    event_gen + yield
    在这个管道里一帧一帧往外吐。每 yield 一次，就多发出一截 body（例如一条 data: {...}\n\n）。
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


@router.post("/chat/stream")
async def chat_stream(
    data: ChatRequest,
    auth: tuple[User, str] = Depends(get_current_user_and_token),
):
    """AI 对话入口：LAB_AGENT_ENABLED 时走 Harness Agent，否则占位。"""
    current_user, token = auth

    # 角色门禁放在特性开关之前：admin 即使开关关闭也拿不到占位 SSE
    if current_user.role != "student":
        raise BusinessException(message="当前角色暂不支持智能助手", code=403)

    # 写模式的暂停还没有 SSE 事件。开了写却没开 HTTP 通道时，不要让旧前端走进半截对话。
    if settings.LAB_AGENT_WRITE_ENABLED and not settings.LAB_AGENT_WRITE_HTTP_ENABLED:
        return _error_response("WRITE_CHANNEL_NOT_READY")

    if not settings.LAB_AGENT_ENABLED:
        return _placeholder_response()

    from app.utils.datetime_utils import today_str
    from harness_engineering.agent.schema import AgentUnavailable, LabContext
    from harness_engineering.api_view import get_agent_loader
    from harness_engineering.api_view.stream_adapter import stream_agent_reply

    loader = get_agent_loader()  # 一个进程中只要一个loader(creat_main_agent)，得到单例agent
    # 每个请求取一次服务器日期。提示词、缓存 key、trace 共用这一个值，避免跨午夜各取各的。
    ctx = LabContext(
        user_id=current_user.id,
        username=current_user.username,
        name=current_user.name,
        role=current_user.role,
        today=today_str(),
    )
    request_id = uuid4().hex
    thread_id = data.thread_id or uuid4().hex
    # 内部 key 只进图的 config。trace 和 done 继续用上面的公开 id。
    checkpoint_key = None
    if settings.checkpointer_enabled:
        from harness_engineering.api_view.checkpointer import checkpoint_key_for

        try:
            checkpoint_key = checkpoint_key_for(current_user.id, thread_id)
        except ValueError:
            async def _bad_thread():
                yield _sse_line(
                    {"type": "error", "error_code": "INVALID_THREAD_ID"}
                )

            return StreamingResponse(
                _bad_thread(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                },
            )

    from harness_engineering.api_view.trace_recorder import TurnTrace, get_trace_writer

    trace = TurnTrace(
        ctx=ctx,
        messages=data.messages,
        request_id=request_id,
        thread_id=thread_id,
        model=settings.LLM_MODEL,
        writer=get_trace_writer(),
    )

    async def event_gen():
        yield _sse_line({"type": "status", "message": "正在准备…"})
        try:
            agent = await loader.get(ctx, token)
            yield _sse_line({"type": "status", "message": "正在思考…"})
            from harness_engineering.agent.rubric import load_readonly_rubric

            # 每请求读一次。配置坏了返回 None，问答照常，不把 rubric 文本写进 SSE。
            rubric = load_readonly_rubric()
            async for event in stream_agent_reply(
                agent,
                data.messages,
                thread_id=thread_id,
                checkpoint_key=checkpoint_key,
                token_mode="buffered" if rubric else "stream",
                on_auth_expired=lambda: loader.invalidate(ctx, token),
                trace=trace,
                rubric=rubric,
            ):
                yield _sse_line(event)
                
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
            yield _sse_line(
                {
                    "type": "error",
                    "error_code": exc.code,
                }
            )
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
            yield _sse_line(
                {
                    "type": "error",
                    "error_code": "AGENT_RUNTIME_ERROR",
                }
            )
        finally:
            await _flush_trace_safely(trace, request_id)
            logger.info(
                "ai chat done user=%s request=%s outcome=%s",
                current_user.id,
                request_id,
                trace.record().get("outcome"),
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

