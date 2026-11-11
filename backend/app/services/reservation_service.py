import asyncio
import logging
import time
from datetime import datetime, timedelta

from sqlalchemy import func, update
from sqlalchemy.orm import Session, selectinload

from app.common.enums import (
    OCCUPYING_STATUSES,
    PURPOSES_REQUIRE_COURSE,
    CancelSource,
    LabType,
    ReservationStatus,
    TrainingStatus,
)
from app.common.exceptions import BusinessException
from app.common.response import PageResponse
from app.database import SessionLocal
from app.models.equipment import Equipment
from app.models.lab import Lab
from app.models.reservation import Reservation, ReservationItem
from app.models.user import User
from app.schemas.reservation import (
    ReservationCreateRequest,
    ReservationItemResponse,
    ReservationResponse,
)
from app.services import (
    lab_schedule_service,
    no_show_service,
    reservation_rules,
    training_service,
)
from app.services.reservation_rules import RuleIssue
from app.utils.datetime_utils import (
    current_datetime,
    current_time_str,
    is_valid_date,
    is_valid_time,
    parse_date,
    parse_time,
    today_str,
)

logger = logging.getLogger(__name__)

CHECKIN_WINDOW_MINUTES = 15
CHECKOUT_GRACE_HOURS = 2
AUTO_CLOSE_NOTE = "超时未签退，系统自动结束"


def get_reservation_page_list(
    db: Session,
    current_user: User,
    page: int,
    page_size: int,
    status: int | None = None,
    no_show_voided: int | None = None,
):
    """查询预约的记录"""
    query = db.query(Reservation).options(
        selectinload(Reservation.items).selectinload(ReservationItem.equipment),
        selectinload(Reservation.voided_by_user),
    )
    if current_user.role != "admin":
        query = query.filter(Reservation.user_id == current_user.id)
    if status is not None:
        query = query.filter(Reservation.status == status)
    if no_show_voided is not None:
        query = query.filter(
            Reservation.status == ReservationStatus.NO_SHOW,
            Reservation.no_show_voided == no_show_voided,
        )
    total = query.count()
    items = (
        query.order_by(Reservation.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    result = []
    for item in items:
        res = ReservationResponse.model_validate(item)
        res.user_name = item.user.name if item.user else None
        res.lab_name = item.lab.name if item.lab else None
        res.voided_by_name = (
            item.voided_by_user.name if item.voided_by_user else None
        )
        details = []
        for detail in item.items:
            row = ReservationItemResponse.model_validate(detail)
            row.equipment_name = detail.equipment.name if detail.equipment else None
            details.append(row)
        res.items = details
        if item.status in OCCUPYING_STATUSES:
            lab = item.lab
            if lab.type == LabType.EXCLUSIVE.value:
                res.remaining_seats = 0
            else:
                occupied = (
                    db.query(func.sum(Reservation.people_count))
                    .filter(
                        Reservation.lab_id == item.lab_id,
                        Reservation.date == item.date,
                        Reservation.status.in_(OCCUPYING_STATUSES),
                        Reservation.start_time < item.end_time,
                        Reservation.end_time > item.start_time,
                    )
                    .scalar()
                    or 0
                )
                res.remaining_seats = lab.capacity - int(occupied)
        result.append(res)

    return PageResponse(list=result, total=total)


def _raise_issue(issue: RuleIssue | None):
    if issue is None:
        return
    raise BusinessException(
        message=issue.message,
        reason_code=issue.reason_code,
        details=issue.details,
    )


def create_reservation(db: Session, current_user: User, data: ReservationCreateRequest):
    """创建预约记录。按基础字段、对象、开放时间、同人同时段、座位、台数、培训的顺序校验后再写入"""
    current_date = today_str()
    current_time = current_time_str()
    course = (data.course or "").strip()

    if data.purpose in PURPOSES_REQUIRE_COURSE and not course:
        raise BusinessException(message="该用途下必须填写课程/课题")

    seen_equipment_ids = set()
    for item in data.items:
        if item.equipment_id in seen_equipment_ids:
            equipment = (
                db.query(Equipment).filter(Equipment.id == item.equipment_id).first()
            )
            name = equipment.name if equipment else str(item.equipment_id)
            raise BusinessException(message=f"设备「{name}」重复选择")
        seen_equipment_ids.add(item.equipment_id)

    if not is_valid_date(data.date):
        raise BusinessException(message="日期格式应为 YYYY-MM-DD")
    if not is_valid_time(data.start_time) or not is_valid_time(data.end_time):
        raise BusinessException(message="时间格式应为 HH:MM")

    if data.date < current_date:
        raise BusinessException(message="预约日期不能小于当前的日期")
    if data.end_time <= data.start_time:
        raise BusinessException(message="预约的结束时间不能小于开始时间")
    if data.date == current_date and data.start_time < current_time:
        raise BusinessException(message="预约开始时间不能小于当前的时间")

    _raise_issue(
        reservation_rules.no_show_limit_issue(
            no_show_service.get_no_show_count(db, current_user.id)
        )
    )

    lab = db.query(Lab).filter(Lab.id == data.lab_id).first()
    if not lab:
        raise BusinessException(message="实验室不存在")
    _raise_issue(reservation_rules.lab_status_issue(lab))
    _raise_issue(reservation_rules.lab_capacity_config_issue(lab, data.people_count))

    equipment_map = {}
    if data.items:
        rows = (
            db.query(Equipment)
            .filter(Equipment.id.in_([item.equipment_id for item in data.items]))
            .all()
        )
        equipment_map = {row.id: row for row in rows}
    for item in data.items:
        equipment = equipment_map.get(item.equipment_id)
        if not equipment:
            raise BusinessException(message="实验室设备不存在")
        if equipment.lab_id != data.lab_id:
            raise BusinessException(message=f"设备「{equipment.name}」不属于所选实验室")
    for item in data.items:
        _raise_issue(reservation_rules.equipment_maintenance_issue(equipment_map[item.equipment_id]))

    open_status = lab_schedule_service.resolve_open_status(db, lab, data.date)
    _raise_issue(
        reservation_rules.open_status_issue(open_status, data.start_time, data.end_time)
    )

    # 同一天内比较钟点；跨实验室也限制。边界相接不算重叠。
    own_conflict = (
        db.query(Reservation)
        .filter(
            Reservation.user_id == current_user.id,
            Reservation.date == data.date,
            Reservation.status.in_(OCCUPYING_STATUSES),
            Reservation.start_time < data.end_time,
            Reservation.end_time > data.start_time,
        )
        .order_by(Reservation.id)
        .first()
    )
    _raise_issue(reservation_rules.user_conflict_issue(own_conflict))

    overlapped = (
        db.query(Reservation)
        .options(selectinload(Reservation.items))
        .filter(
            Reservation.lab_id == data.lab_id,
            Reservation.date == data.date,
            Reservation.status.in_(OCCUPYING_STATUSES),
            Reservation.start_time < data.end_time,
            Reservation.end_time > data.start_time,
        )
        .all()
    )
    _raise_issue(
        reservation_rules.lab_occupancy_issue(
            lab,
            data.people_count,
            len(overlapped),
            sum(row.people_count for row in overlapped),
        )
    )

    for item in data.items:
        equipment = equipment_map[item.equipment_id]
        occupied_qty = sum(
            detail.quantity
            for row in overlapped
            for detail in row.items
            if detail.equipment_id == item.equipment_id
        )
        _raise_issue(
            reservation_rules.equipment_quantity_issue(equipment, occupied_qty, item.quantity)
        )

    training_ids = [
        item.equipment_id
        for item in data.items
        if equipment_map[item.equipment_id].require_training
    ]
    snapshots = training_service.get_training_snapshots(
        db, current_user.id, training_ids, data.date
    )
    for item in data.items:
        equipment = equipment_map[item.equipment_id]
        snapshot = snapshots.get(equipment.id)
        if not equipment.require_training:
            status, expires_at = TrainingStatus.NOT_REQUIRED, None
        elif snapshot is None:
            status, expires_at = TrainingStatus.MISSING, None
        else:
            status, expires_at = snapshot.status, snapshot.expires_at
        _raise_issue(reservation_rules.training_issue(equipment, status, expires_at))

    reservation = Reservation(
        user_id=current_user.id,
        lab_id=data.lab_id,
        date=data.date,
        start_time=data.start_time,
        end_time=data.end_time,
        purpose=data.purpose.value,
        people_count=data.people_count,
        course=course or None,
        remark=data.remark,
        status=ReservationStatus.PENDING,
    )
    reservation.items = [
        ReservationItem(equipment_id=item.equipment_id, quantity=item.quantity)
        for item in data.items
    ]
    db.add(reservation)
    db.commit()
    logger.info(
        "reservation created: id=%s user_id=%s lab_id=%s date=%s time=%s-%s",
        reservation.id,
        current_user.id,
        data.lab_id,
        data.date,
        data.start_time,
        data.end_time,
    )


def cancel_reservation(db: Session, current_user: User, reservation_id: int):
    """学生取消预约"""
    item = db.query(Reservation).filter(Reservation.id == reservation_id).first()
    if not item:
        raise BusinessException(message="预约记录不存在")
    if item.user_id != current_user.id:
        raise BusinessException(message="无权限", code=403)
    if item.status != ReservationStatus.PENDING:
        raise BusinessException(message="当前状态无法取消")
    item.status = ReservationStatus.CANCELLED
    item.cancel_source = CancelSource.STUDENT.value
    db.commit()
    logger.info(
        "reservation status changed: id=%s %s -> %s actor=%s source=%s",
        item.id,
        ReservationStatus.PENDING,
        ReservationStatus.CANCELLED,
        current_user.id,
        item.cancel_source,
    )


def audit_reservation(db: Session, reservation_id: int, status: int, reason: str | None):
    """管理员审核预约"""
    if status not in [ReservationStatus.APPROVED, ReservationStatus.REJECTED]:
        raise BusinessException(message="审核状态错误")
    item = db.query(Reservation).filter(Reservation.id == reservation_id).first()
    if not item:
        raise BusinessException(message="预约记录不存在")
    if item.status != ReservationStatus.PENDING:
        raise BusinessException(message="当前状态不支持审核")
    if status == ReservationStatus.REJECTED:
        reason = (reason or "").strip()
        if not reason:
            raise BusinessException(message="拒绝必须填写原因")
    else:
        reason = None
    old_status = item.status
    item.status = status
    item.reason = reason
    db.commit()
    logger.info(
        "reservation status changed: id=%s %s -> %s",
        item.id,
        old_status,
        status,
    )


def _checkin_deadline_for(date: str, start_time: str, end_time: str) -> datetime:
    day = parse_date(date)
    start = datetime.combine(day, parse_time(start_time))
    end = datetime.combine(day, parse_time(end_time))
    return min(start + timedelta(minutes=CHECKIN_WINDOW_MINUTES), end)


def _checkin_deadline(item: Reservation) -> datetime:
    return _checkin_deadline_for(item.date, item.start_time, item.end_time)


def _checkout_deadline_for(date: str, end_time: str) -> datetime:
    day = parse_date(date)
    end = datetime.combine(day, parse_time(end_time))
    return end + timedelta(hours=CHECKOUT_GRACE_HOURS)


def check_in_reservation(
    db: Session,
    current_user: User,
    reservation_id: int,
):
    item = db.query(Reservation).filter(Reservation.id == reservation_id).first()
    if not item:
        raise BusinessException(message="预约记录不存在")

    if item.user_id != current_user.id:
        raise BusinessException(message="无权限", code=403)

    if item.status != ReservationStatus.APPROVED:
        raise BusinessException(message="当前状态无法签到")

    now = current_datetime()
    item_date = parse_date(item.date)

    if item_date != now.date():
        if item_date > now.date():
            raise BusinessException(message="未到签到日期")
        raise BusinessException(message="已超过签到日期")

    start = datetime.combine(item_date, parse_time(item.start_time))
    deadline = _checkin_deadline(item)

    if now < start:
        raise BusinessException(message="未到签到时间")
    if now > deadline:
        raise BusinessException(message="已超过签到时间，不能签到")

    result = db.execute(
        update(Reservation)
        .where(
            Reservation.id == reservation_id,
            Reservation.status == ReservationStatus.APPROVED,
        )
        .values(
            status=ReservationStatus.IN_USE,
            check_in_time=now,
        )
        .execution_options(synchronize_session=False)
    )

    if result.rowcount != 1:
        db.rollback()
        raise BusinessException(message="当前状态无法签到")

    db.commit()
    logger.info(
        "reservation checked in: id=%s user_id=%s check_in_time=%s",
        reservation_id,
        current_user.id,
        now,
    )


def check_out_reservation(
    db: Session,
    current_user: User,
    reservation_id: int,
    usage_note: str | None = None,
):
    item = db.query(Reservation).filter(Reservation.id == reservation_id).first()
    if not item:
        raise BusinessException(message="预约记录不存在")

    if item.user_id != current_user.id:
        raise BusinessException(message="无权限", code=403)

    if item.status != ReservationStatus.IN_USE:
        if item.status == ReservationStatus.COMPLETED and item.auto_closed == 1:
            raise BusinessException(message="预约已超时自动结束")
        raise BusinessException(message="当前状态无法签退")

    now = current_datetime()
    if now > _checkout_deadline_for(item.date, item.end_time):
        raise BusinessException(message="已超过签退时限，系统将自动结束")

    note = (usage_note or "").strip() or None
    if note and len(note) > 255:
        raise BusinessException(message="使用备注不能超过 255 个字")

    result = db.execute(
        update(Reservation)
        .where(
            Reservation.id == reservation_id,
            Reservation.status == ReservationStatus.IN_USE,
        )
        .values(
            status=ReservationStatus.COMPLETED,
            check_out_time=now,
            usage_note=note,
        )
        .execution_options(synchronize_session=False)
    )

    if result.rowcount != 1:
        db.rollback()
        latest = (
            db.query(Reservation).filter(Reservation.id == reservation_id).first()
        )
        if (
            latest
            and latest.status == ReservationStatus.COMPLETED
            and latest.auto_closed == 1
        ):
            raise BusinessException(message="预约已超时自动结束")
        raise BusinessException(message="当前状态无法签退")

    db.commit()
    logger.info(
        "reservation checked out: id=%s user_id=%s auto_closed=0",
        reservation_id,
        current_user.id,
    )


def expire_pending_reservations():
    """把已过结束时间的待审核申请标成已过期"""
    db = SessionLocal()
    try:
        today = today_str()
        time = current_time_str()
        items = db.query(Reservation).filter(Reservation.status == 0).all()
        changed = 0
        for item in items:
            if item.date < today or (item.date == today and item.end_time <= time):
                item.status = ReservationStatus.EXPIRED
                changed += 1
                logger.debug("reservation expired: id=%s", item.id)
        if changed:
            db.commit()
        return changed
    finally:
        db.close()


def auto_close_overdue_reservations():
    """把超过 end_time + 2 小时仍未签退的使用中预约自动结束"""
    db = SessionLocal()
    try:
        now = current_datetime()
        rows = (
            db.query(
                Reservation.id,
                Reservation.date,
                Reservation.end_time,
            )
            .filter(
                Reservation.status == ReservationStatus.IN_USE,
                Reservation.date <= today_str(),
            )
            .all()
        )

        closed = 0
        for reservation_id, date, end_time in rows:
            deadline = _checkout_deadline_for(date, end_time)
            if now <= deadline:
                continue

            result = db.execute(
                update(Reservation)
                .where(
                    Reservation.id == reservation_id,
                    Reservation.status == ReservationStatus.IN_USE,
                )
                .values(
                    status=ReservationStatus.COMPLETED,
                    auto_closed=1,
                    usage_note=AUTO_CLOSE_NOTE,
                )
                .execution_options(synchronize_session=False)
            )

            if result.rowcount == 1:
                closed += 1
                logger.debug("reservation auto closed: id=%s", reservation_id)
                db.commit()
            else:
                db.rollback()
        return closed
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def mark_no_show_reservations():
    """把超过签到截止时间仍未签到的已通过预约标记为爽约"""
    db = SessionLocal()
    try:
        now = current_datetime()
        rows = (
            db.query(
                Reservation.id,
                Reservation.date,
                Reservation.start_time,
                Reservation.end_time,
            )
            .filter(
                Reservation.status == ReservationStatus.APPROVED,
                Reservation.date <= today_str(),
                Reservation.check_in_time.is_(None),
            )
            .all()
        )

        marked = 0
        for reservation_id, date, start_time, end_time in rows:
            deadline = _checkin_deadline_for(date, start_time, end_time)
            if now <= deadline:
                continue

            result = db.execute(
                update(Reservation)
                .where(
                    Reservation.id == reservation_id,
                    Reservation.status == ReservationStatus.APPROVED,
                    Reservation.check_in_time.is_(None),
                )
                .values(status=ReservationStatus.NO_SHOW)
                .execution_options(synchronize_session=False)
            )

            if result.rowcount == 1:
                marked += 1
                logger.debug("reservation no show: id=%s", reservation_id)
                db.commit()
            else:
                db.rollback()
        return marked
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def run_reservation_scan_once():
    """跑一轮扫描并打 summary。失败时向上抛，由循环记录。"""
    started = time.perf_counter()
    logger.info("reservation scan started")
    expired = expire_pending_reservations()
    auto_closed = auto_close_overdue_reservations()
    no_show = mark_no_show_reservations()
    cost_ms = (time.perf_counter() - started) * 1000
    logger.info(
        "reservation scan finished: expired=%s auto_closed=%s no_show=%s cost=%.0fms",
        expired,
        auto_closed,
        no_show,
        cost_ms,
    )


async def run_reservation_scan():
    """每分钟执行一次预约相关扫描"""
    while True:
        try:
            await asyncio.to_thread(run_reservation_scan_once)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("reservation scan failed")
        await asyncio.sleep(60)
