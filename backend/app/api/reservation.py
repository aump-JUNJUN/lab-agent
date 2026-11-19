from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.common.response import Response
from app.database import get_db
from app.dependencies.auth import get_current_admin, get_current_user
from app.models.user import User
from app.schemas.reservation import (
    AuditReservationRequest,
    CheckOutReservationRequest,
    ReservationCreateRequest,
    VoidNoShowRequest,
)
from app.services import availability_service, no_show_service, reservation_service

router = APIRouter(prefix="/reservation", tags=["预约相关接口"])


@router.get("/list")
def get_reservation_page_list(
    page: int = 1,
    page_size: int = 10,
    status: int | None = None,
    no_show_voided: int | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """分页查询预约。登录用户可调用；普通用户只能看到自己的记录"""
    res = reservation_service.get_reservation_page_list(
        db, current_user, page, page_size, status, no_show_voided
    )
    return Response.success(data=res)


@router.get("/mine")
def get_my_reservation_page_list(
    page: int = 1,
    page_size: int = 10,
    status: int | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """分页查询当前登录用户自己的预约。任何角色都固定按 JWT 用户过滤。"""
    res = reservation_service.get_reservation_page_list(
        db, current_user, page, page_size, status, None, force_mine=True
    )
    return Response.success(data=res)


@router.get("/mine-summary")
def get_mine_summary(
    days: int = Query(7, ge=1, le=30),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """当前用户近期仍占用名额的预约概览。"""
    res = reservation_service.get_mine_summary(db, current_user, days)
    return Response.success(data=res)


@router.get("/no-show-status")
def get_no_show_status(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """当前用户未核销爽约次数与是否被限制新预约。"""
    return Response.success(
        data=no_show_service.get_no_show_status(db, current_user.id)
    )


@router.get("/availability")
def get_reservation_availability(
    date: str,
    start_time: str,
    end_time: str,
    people_count: int = 1,
    lab_id: int | None = None,
    lab_keywords: str | None = None,
    equipment_keywords: str | None = None,
    page: int = 1,
    page_size: int = 20,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """可约查询。登录用户可调用，只读，不产生预约记录。"""
    res = availability_service.get_availability(
        db,
        current_user,
        date=date,
        start_time=start_time,
        end_time=end_time,
        people_count=people_count,
        lab_id=lab_id,
        lab_keywords=lab_keywords,
        equipment_keywords=equipment_keywords,
        page=page,
        page_size=page_size,
    )
    return Response.success(data=res)


@router.post("")
def create_reservation(
    data: ReservationCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """提交一条预约。登录用户可调用"""
    reservation_service.create_reservation(db, current_user, data)
    return Response.success()


@router.put("/{reservation_id}/cancel")
def cancel_reservation(
    reservation_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """取消指定预约。登录用户可调用，只能取消自己的记录"""
    reservation_service.cancel_reservation(db, current_user, reservation_id)
    return Response.success()


@router.put("/{reservation_id}/audit")
def audit_reservation(
    reservation_id: int,
    data: AuditReservationRequest,
    current_user: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """审核指定预约，通过或拒绝。仅管理员可调用"""
    reservation_service.audit_reservation(
        db, reservation_id, data.status, data.reason
    )
    return Response.success()


@router.put("/{reservation_id}/check-in")
def check_in_reservation(
    reservation_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """签到。登录用户可调用，只能签到自己的预约"""
    reservation_service.check_in_reservation(db, current_user, reservation_id)
    return Response.success()


@router.put("/{reservation_id}/check-out")
def check_out_reservation(
    reservation_id: int,
    data: CheckOutReservationRequest | None = None,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """签退。登录用户可调用，只能签退自己的使用中预约"""
    reservation_service.check_out_reservation(
        db,
        current_user,
        reservation_id,
        data.usage_note if data else None,
    )
    return Response.success()


@router.put("/{reservation_id}/void-no-show")
def void_no_show(
    reservation_id: int,
    data: VoidNoShowRequest,
    current_user: User = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    """核销单条爽约。仅管理员可调用"""
    no_show_service.void_no_show(
        db,
        current_user,
        reservation_id,
        data.reason,
    )
    return Response.success(message="核销成功")
