from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.common.exceptions import BusinessException
from app.common.response import Response
from app.database import get_db
from app.dependencies.auth import get_current_admin, get_current_user
from app.models.lab import Lab
from app.models.user import User
from app.schemas.lab_schedule import (
    LabOpenStatusResponse,
    LabScheduleItem,
    LabScheduleSaveRequest,
)
from app.services import lab_schedule_service

router = APIRouter(prefix="/lab", tags=["实验室作息"])


@router.get("/{lab_id}/schedule")
def get_lab_schedule(
    lab_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    lab = db.query(Lab).filter(Lab.id == lab_id).first()
    if not lab:
        raise BusinessException(message="实验室不存在")
    res = lab_schedule_service.get_lab_schedule(db, lab_id)
    return Response.success(data=[LabScheduleItem.model_validate(row) for row in res])


@router.put("/{lab_id}/schedule")
def save_lab_schedule(
    lab_id: int,
    data: LabScheduleSaveRequest,
    current_user: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    rows = lab_schedule_service.save_lab_schedule(db, lab_id, data.schedules)
    return Response.success(data=[LabScheduleItem.model_validate(row) for row in rows])


@router.get("/{lab_id}/open-status")
def get_lab_open_status(
    lab_id: int,
    date: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    lab = db.query(Lab).filter(Lab.id == lab_id).first()
    if not lab:
        raise BusinessException(message="实验室不存在")

    # 整间关闭优先于作息/闭馆
    if lab.status != 1:
        return Response.success(
            data=LabOpenStatusResponse(
                lab_id=lab.id,
                lab_name=lab.name,
                date=date,
                is_open=False,
                reason_code="LAB_CLOSED",
                message="实验室已关闭",
            )
        )

    status = lab_schedule_service.resolve_open_status(db, lab, date)
    return Response.success(
            data=LabOpenStatusResponse(
                lab_id=lab.id,
                lab_name=lab.name,
                date=date,
                is_open=status.is_open,
            open_time=status.open_time,
            close_time=status.close_time,
            reason_code=status.reason_code,
            message=status.message,
            closure_reason=status.closure_reason,
        )
    )
