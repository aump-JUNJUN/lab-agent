import asyncio
import json

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app.dependencies.auth import get_current_user
from app.models.user import User
from app.schemas.ai import ChatRequest
from app.services import agent_service, agent_tools

router = APIRouter(prefix="/ai", tags=["AI相关的API"])


def _sse_line(payload: dict) -> str:
    """拼一条 SSE 帧，以空行结束。"""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("/chat/stream")
async def chat_stream(
    data: ChatRequest,
    current_user: User = Depends(get_current_user),
):
    # 只保存标量 ID，不把鉴权依赖中的 ORM 对象交给流式工具。
    user_id = current_user.id

    async def event_gen():
        # 核对账号是同步查询，放到线程里，不堵事件循环。
        # 后面的查库发生在工具线程里，这里不再打开会话。
        if not await asyncio.to_thread(agent_tools.user_can_chat, user_id):
            yield _sse_line({"type": "error", "message": "用户不存在或已被禁用，请重新登录"})
            return
        async for event in agent_service.stream_agent(user_id, data):
            yield _sse_line(event)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
