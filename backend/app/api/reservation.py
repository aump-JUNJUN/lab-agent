import logging
import time
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query
from sqlalchemy.orm import Session

from app.common.exceptions import BusinessException
from app.common.response import Response
from app.config import settings
from app.database import get_db
from app.dependencies.auth import get_current_admin, get_current_user
from app.models.user import User
from app.schemas.reservation import (
    AuditReservationRequest,
    CheckOutReservationRequest,
    ReservationCreateRequest,
    VoidNoShowRequest,
)
from app.services import (
    availability_service,
    idempotency_service,
    no_show_service,
    reservation_service,
)

logger = logging.getLogger(__name__)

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

    # 这个参数的类型是字符串或空，额外声明它从名为 Idempotency-Key 的请求头来。= None 是真正的默认值。
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
):
    """
    提交一条预约。登录用户可调用。带 Idempotency-Key 时同一次确认只写一张。
    
    流程就是你说的这三步：先查账本这张入门表，放行之后才走预约那套业务，业务做完再把结果写回账本。

    整段过程在数据库里是三笔提交，所以不是一个数据库事务。要保住的原子性落在放行之后的那一笔上：

    预约插进去、账本改成 success，在同一次 commit 里。要么两样都留下，要么两样都没有。
    业务没写成，这次预约上的改动先回滚，账本再改成 failed。预约表里不留这张单，账本记的是「这次没写成，同一把钥匙还可以再试」。
    
    这套幂等是做在原来的创建预约接口上的，不是做在 Agent 里面。任何调用 POST /api/reservation 的一方，只要带上 Idempotency-Key，都会走同一张账本。Agent 的创建工具只是第一个打算带这把钥匙的调用方。
    """
    raw_key = (idempotency_key or "").strip()

    if not raw_key or not settings.LAB_AGENT_IDEMPOTENCY_ENABLED:
        reservation = reservation_service.create_reservation(db, current_user, data)
        return Response.success(data=reservation_service.create_result_payload(reservation))

    started = time.perf_counter()
    key = idempotency_service.normalize_key(raw_key)
    request_hash = idempotency_service.build_request_hash(data)
    record = idempotency_service.begin(
        db,
        user_id=current_user.id,
        key=key,
        operation=idempotency_service.OP_CREATE,
        request_hash=request_hash,
    )

    if record.replay is not None:
        logger.info(
            "idempotency replay: record_id=%s user_id=%s elapsed_ms=%.0f",
            record.record_id,
            current_user.id,
            (time.perf_counter() - started) * 1000,
        )
        return Response.success(data=record.replay)

    try:
        reservation = reservation_service.create_reservation(
            db,
            current_user,
            data,
            idempotency_record_id=record.record_id,
        )
    except BusinessException as exc:
        idempotency_service.mark_failed(db, record.record_id, exc)
        raise
    except Exception:
        idempotency_service.mark_failed(db, record.record_id)
        raise

    return Response.success(data=reservation_service.create_result_payload(reservation))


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
