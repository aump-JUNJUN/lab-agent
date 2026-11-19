import logging
from datetime import timedelta

from sqlalchemy import func, update
from sqlalchemy.orm import Session

from app.common.enums import NO_SHOW_LIMIT, NO_SHOW_WINDOW_DAYS, ReservationStatus
from app.common.exceptions import BusinessException
from app.models.reservation import Reservation
from app.models.user import User
from app.schemas.reservation import NoShowStatusResponse
from app.utils.datetime_utils import current_datetime, parse_date, today_str

logger = logging.getLogger(__name__)


def _window_start() -> str:
    """近 90 天窗口的起始日期，包含边界当天。"""
    return (parse_date(today_str()) - timedelta(days=NO_SHOW_WINDOW_DAYS)).strftime(
        "%Y-%m-%d"
    )


def get_no_show_count(db: Session, user_id: int) -> int:
    """统计用户近 90 天内未核销的爽约次数。"""
    return (
        db.query(func.count(Reservation.id))
        .filter(
            Reservation.user_id == user_id,
            Reservation.status == ReservationStatus.NO_SHOW,
            Reservation.no_show_voided == 0,
            Reservation.date >= _window_start(),
        )
        .scalar()
        or 0
    )


def get_no_show_status(db: Session, user_id: int) -> NoShowStatusResponse:
    """当前用户近 90 天未核销爽约状态。口径与 get_no_show_count 一致。"""
    count = get_no_show_count(db, user_id)
    return NoShowStatusResponse(
        count=count,
        limit=NO_SHOW_LIMIT,
        window_days=NO_SHOW_WINDOW_DAYS,
        window_start=_window_start(),
        blocked=count >= NO_SHOW_LIMIT,
        remaining=max(NO_SHOW_LIMIT - count, 0),
    )


def void_no_show(
    db: Session,
    admin: User,
    reservation_id: int,
    reason: str,
) -> None:
    """管理员核销一条爽约记录。"""
    if admin.role != "admin":
        raise BusinessException(message="无权限", code=403)

    item = db.query(Reservation).filter(Reservation.id == reservation_id).first()
    if not item:
        raise BusinessException(message="预约记录不存在")
    if item.status != ReservationStatus.NO_SHOW:
        raise BusinessException(message="只有爽约记录可以核销")
    if item.no_show_voided == 1:
        raise BusinessException(message="该爽约记录已核销")

    reason = (reason or "").strip()
    if not reason:
        raise BusinessException(message="核销必须填写原因")
    if len(reason) > 255:
        raise BusinessException(message="核销原因不能超过 255 个字")

    result = db.execute(
        update(Reservation)
        .where(
            Reservation.id == reservation_id,
            Reservation.status == ReservationStatus.NO_SHOW,
            Reservation.no_show_voided == 0,
        )
        .values(
            no_show_voided=1,
            void_reason=reason,
            voided_by=admin.id,
            voided_at=current_datetime(),
        )
        .execution_options(synchronize_session=False)
    )

    if result.rowcount != 1:
        db.rollback()
        raise BusinessException(message="该爽约记录已核销")

    db.commit()
    logger.info(
        "reservation no-show voided: id=%s admin_id=%s reason=%s",
        reservation_id,
        admin.id,
        reason[:80],
    )
