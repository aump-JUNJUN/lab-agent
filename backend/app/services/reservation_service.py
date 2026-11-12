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


def _user_overlap_query(db: Session, user_id: int, data: ReservationCreateRequest):
    """本人当天、时段有重叠、仍占着名额的预约。

    抽成函数是因为锁内复检要把同一段条件查两次：先锁已经存在的重叠行；
    一条都没有时，锁用户那一行后再查一遍。跨实验室也算冲突，边界相接不算重叠。
    """
    return db.query(Reservation).filter(
        Reservation.user_id == user_id,
        Reservation.date == data.date,
        Reservation.status.in_(OCCUPYING_STATUSES),
        Reservation.start_time < data.end_time,
        Reservation.end_time > data.start_time,
    )


def _lab_overlap_query(db: Session, data: ReservationCreateRequest):
    """本实验室当天、时段有重叠、仍占着名额的预约，并带上设备明细。

    座位人数和设备台数都是把这些行加总。同样要查两次：先锁重叠的预约行；
    一条都没有时，锁实验室那一行后再查一遍，不能拿第一次的空列表做判断。
    """
    return (
        db.query(Reservation)
        .options(selectinload(Reservation.items))
        .filter(
            Reservation.lab_id == data.lab_id,
            Reservation.date == data.date,
            Reservation.status.in_(OCCUPYING_STATUSES),
            Reservation.start_time < data.end_time,
            Reservation.end_time > data.start_time,
        )
    )


def _recheck_create_under_lock(
    db: Session,
    current_user: User,
    data: ReservationCreateRequest,
    lab: Lab,
    equipment_map: dict,
):
    """插入前在行锁里再判一次会抢的四条规则：本人时段、爽约次数、座位、设备台数。

    函数上方的检查不加锁，两个人可以同时读到「还没占」，然后都插入成功。
    这里把四条规则放进同一次锁定，通过之后调用方才插入。
    with_for_update 是 InnoDB 行锁，随本次事务的 commit 或 rollback 释放，不用手动解锁。
    锁的顺序固定为先用户、后实验室，和爽约扫描（只锁用户）一致，避免互相死锁。

    查到重叠预约就锁这些行，别人再插或改同一批数据会排队。
    一条都没有时锁不住任何预约行，所以改锁用户或实验室那一行让后来的请求排队，
    然后再查一次。第二次的结果才用来判断，不能沿用第一次的空列表。
    """

    # 本人时段：有重叠行就锁住它；没有就锁用户行，挡住同时插入的另一个请求后再查。
    # 上下两段 own_conflict 都在预约表上。只要重叠预约已经写进这张表，两段都是锁这些预约行，所以条件一模一样。
    own_conflict = (
        _user_overlap_query(db, current_user.id, data)
        .order_by(Reservation.id)
        .with_for_update()
        .first()
    )
    if own_conflict is None:
        locked_user = (
            db.query(User)
            .filter(User.id == current_user.id)
            .with_for_update()
            .first()
        )
        if not locked_user:
            raise BusinessException(message="用户不存在")
        own_conflict = (
            _user_overlap_query(db, current_user.id, data)
            .order_by(Reservation.id)
            .with_for_update()
            .first()
        )
    _raise_issue(reservation_rules.user_conflict_issue(own_conflict))


    # 爽约次数：创建本身不加次数。另一边的扫描可能正在把一条已通过预约标成爽约，
    # 把次数从 1 加成 2。这里在用户锁内按未作废记录重数，和扫描排队。
    # 遇见commit 、rollback 、异常时，锁才会自动释放。
    no_show_rows = (
        db.query(Reservation)
        .filter(
            Reservation.user_id == current_user.id,
            Reservation.status == ReservationStatus.NO_SHOW,
            Reservation.no_show_voided == 0,
            Reservation.date >= no_show_service._window_start(),
        )
        .with_for_update() #创建这边是在同一个函数里按顺序往下走，而且还在同一次事务里，上面锁上的用户行到这里还没放开。没释放
        .all()
    )
    _raise_issue(reservation_rules.no_show_limit_issue(len(no_show_rows)))


    # 座位和设备台数共用这批实验室重叠行。没有重叠行时锁实验室，再按锁内的新结果加总。
    overlapped = _lab_overlap_query(db, data).with_for_update().all()
    if not overlapped:
        locked_lab = (
            db.query(Lab).filter(Lab.id == data.lab_id).with_for_update().first()
        )
        if not locked_lab:
            raise BusinessException(message="实验室不存在")
        lab = locked_lab
        overlapped = _lab_overlap_query(db, data).with_for_update().all()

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
            reservation_rules.equipment_quantity_issue(
                equipment, occupied_qty, item.quantity
            )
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

    # 上面的检查不加锁，只让明显不合法的请求先失败，报错顺序保持不变。
    # 防并发靠这一次：锁住相关行，按最新数据再判本人时段、爽约、座位和设备，通过后立刻插入。
    # 因为锁要尽量晚拿、拿了马上用来插入。上面的检查先做完，通过之后才锁，锁完就写库。
    _recheck_create_under_lock(db, current_user, data, lab, equipment_map)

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
    # 只更新仍是待审核的这一行。先读到待审核再改对象，和管理员审核会互相覆盖。
    # rowcount 不是 1 说明这期间状态已经被别人改掉。
    # synchronize_session=False 后内存里的 item.status 不会跟着变，下面日志用常量。
    """
    1. 创建预约要加总别人的人数、台数、爽约次数，还可能往一个还没有预约行的空时段里插入。
    那些数分布在多行上，空结果又锁不住，所以才要 with_for_update()，没有行时再锁用户或实验室。

    2. 取消的目标行一开始就在，条件直接写在这一行上。

    """
    result = db.execute(
        update(Reservation)
        .where(
            Reservation.id == reservation_id,
            Reservation.status == ReservationStatus.PENDING,
        )
        .values(
            status=ReservationStatus.CANCELLED,
            cancel_source=CancelSource.STUDENT.value,
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        db.rollback()
        raise BusinessException(message="状态已变化")
    db.commit()
    logger.info(
        "reservation status changed: id=%s %s -> %s actor=%s source=%s",
        reservation_id,
        ReservationStatus.PENDING,
        ReservationStatus.CANCELLED,
        current_user.id,
        CancelSource.STUDENT.value,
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
    # 和学生取消同一做法：条件里带上待审核，改到恰好一行才提交。
    # 两边同时点时只有一个 rowcount 为 1，另一个得到「状态已变化」。
    result = db.execute(
        update(Reservation)
        .where(
            Reservation.id == reservation_id,
            Reservation.status == ReservationStatus.PENDING,
        )
        .values(status=status, reason=reason)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        db.rollback()
        raise BusinessException(message="状态已变化")
    db.commit()
    logger.info(
        "reservation status changed: id=%s %s -> %s",
        reservation_id,
        ReservationStatus.PENDING,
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
        items = (
            db.query(Reservation.id, Reservation.date, Reservation.end_time)
            .filter(Reservation.status == ReservationStatus.PENDING)
            .all()
        )
        changed = 0
        for reservation_id, date, end_time in items:
            if not (date < today or (date == today and end_time <= time)):
                continue
            # 查出来时是待审核，轮到这一条时可能已被审核或取消。
            # 条件更新改不到就跳过，不把已通过或已取消盖成过期，也不回滚本轮已经改成的行。
            result = db.execute(
                update(Reservation)
                .where(
                    Reservation.id == reservation_id,
                    Reservation.status == ReservationStatus.PENDING,
                )
                .values(status=ReservationStatus.EXPIRED)
                .execution_options(synchronize_session=False)
            )
            if result.rowcount == 1:
                changed += 1
                logger.debug("reservation expired: id=%s", reservation_id)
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
                Reservation.user_id,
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
        for reservation_id, user_id, date, start_time, end_time in rows:
            deadline = _checkin_deadline_for(date, start_time, end_time)
            if now <= deadline:
                continue

            # 先锁该用户，再把这条标成爽约。创建预约会锁同一个用户并重数爽约次数，
            # 这样扫描把次数加到上限时，创建不能仍按旧次数插入。锁随 commit/rollback 释放。
            db.query(User).filter(User.id == user_id).with_for_update().one()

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
