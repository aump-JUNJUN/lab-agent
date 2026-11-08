from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.common.response import Response
from app.database import get_db
from app.dependencies.auth import get_current_admin, get_current_user
from app.models.user import User
from app.schemas.training import TrainingCreateRequest, TrainingUpdateRequest
from app.services import training_service

router = APIRouter(prefix="/training", tags=["培训记录"])


@router.get("/my")
def get_my_training(
    page: int = 1,
    page_size: int = 10,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """当前登录用户的培训记录，分页。"""
    res = training_service.get_my_training_page_list(db, current_user, page, page_size)
    return Response.success(data=res)


@router.get("/list")
def get_training_list(
    page: int = 1,
    page_size: int = 10,
    user_id: int | None = None,
    equipment_id: int | None = None,
    status: str | None = None,
    current_user: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """培训记录分页。仅管理员。"""
    res = training_service.get_training_page_list(
        db, page, page_size, user_id, equipment_id, status
    )
    return Response.success(data=res)


@router.post("")
def create_training(
    data: TrainingCreateRequest,
    current_user: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """登记一条培训记录。仅管理员。"""
    res = training_service.create_training(db, current_user, data)
    return Response.success(data=res)


@router.put("/{training_id}")
def update_training(
    training_id: int,
    data: TrainingUpdateRequest,
    current_user: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """修改日期或备注。仅管理员。"""
    res = training_service.update_training(db, training_id, data)
    return Response.success(data=res)


@router.delete("/{training_id}")
def delete_training(
    training_id: int,
    current_user: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """删除培训记录。仅管理员；不影响已有预约。"""
    training_service.delete_training(db, training_id)
    return Response.success()
