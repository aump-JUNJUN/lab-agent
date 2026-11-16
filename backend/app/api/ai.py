import json

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from app.dependencies.auth import get_current_user
from app.models.user import User
from app.schemas.ai import ChatRequest

router = APIRouter(prefix="/ai", tags=["AI相关的API"])


def _sse_line(payload: dict) -> str:
    """拼一条 SSE 帧，以空行结束。"""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("/chat/stream")
async def chat_stream(
    data: ChatRequest,
    current_user: User = Depends(get_current_user),
):
    """AI 对话入口（占位）。

    旧 LangGraph Agent（agent_service / agent_tools）已按 Harness 重构方案 A 移除。
    新 harness / lab_mcp 搭建完成前，保持路由与鉴权，向前端返回明确错误事件。
    """
    _ = current_user, data

    async def event_gen():
        yield _sse_line(
            {
                "type": "error",
                "message": "智能助手正在按 Harness 架构重建中，暂时不可用。请稍后再试。",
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
