from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.common.response import Response
from app.database import get_db
from app.dependencies.auth import get_current_admin
from app.models.user import User
from app.schemas.lab_closure import LabClosureCreateRequest
from app.services import lab_schedule_service

router = APIRouter(prefix="/closure", tags=["临时闭馆"])


@router.get("/list")
def get_closure_list(
    page: int = 1,
    page_size: int = 10,
    lab_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    current_user: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    res = lab_schedule_service.get_closure_page_list(
        db, page, page_size, lab_id, date_from, date_to
    )
    return Response.success(data=res)


@router.post("")
def create_closure(
    data: LabClosureCreateRequest,
    current_user: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    count = lab_schedule_service.create_closure(
        db, current_user, data.lab_id, data.date, data.reason
    )
    return Response.success(data={"cancelled_count": count})


@router.delete("/{closure_id}")
def delete_closure(
    closure_id: int,
    current_user: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    lab_schedule_service.delete_closure(db, closure_id)
    return Response.success()
