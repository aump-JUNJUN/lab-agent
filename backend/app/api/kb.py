import logging

from fastapi import APIRouter, Depends

from app.common.exceptions import BusinessException
from app.common.response import Response
from app.dependencies.auth import get_current_user
from app.models.user import User
from app.schemas.kb import KbHit, KbSearchRequest, KbSearchResponse
from app.services import kb_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ai/kb", tags=["知识库"])


@router.post("/search")
def search_kb(
    data: KbSearchRequest,
    current_user: User = Depends(get_current_user),
):
    if current_user.role != "student":
        raise BusinessException(message="当前角色暂不支持智能助手", code=403)

    try:
        hits = kb_service.search_hits(data.query)
    except Exception as exc:
        logger.exception("kb search failed user_id=%s", current_user.id)
        raise BusinessException(
            message="知识库暂时不可用",
            code=503,
            reason_code="KB_UNAVAILABLE",
        ) from exc

    return Response.success(
        data=KbSearchResponse(
            query=data.query,
            has_candidates=bool(hits),
            hits=[KbHit(**hit) for hit in hits],
        )
    )
