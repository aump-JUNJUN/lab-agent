from dataclasses import dataclass

from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.common.constants import (
    DEFAULT_CLOSE_TIME,
    DEFAULT_OPEN_TIME,
    DEFAULT_OPEN_WEEKDAYS,
)
from app.common.enums import OCCUPYING_STATUSES, CancelSource, ReservationStatus
from app.common.exceptions import BusinessException
from app.common.response import PageResponse
from app.models.lab import Lab
from app.models.lab_schedule import LabClosure, LabOpenSchedule
from app.models.reservation import Reservation
from app.models.user import User
from app.schemas.lab_closure import LabClosureResponse
from app.utils.datetime_utils import (
    current_time_str,
    is_valid_date,
    is_valid_time,
    parse_date,
    today_str,
)


@dataclass
class OpenStatus:
    is_open: bool
    open_time: str | None = None
    close_time: str | None = None
    reason_code: str | None = None  # LAB_CLOSED_TEMP / LAB_NOT_OPEN_TODAY / TIME_OUT_OF_OPEN_HOURS
    message: str | None = None
    closure_reason: str | None = None


def build_default_schedule(lab_id: int) -> list[LabOpenSchedule]:
    """生成默认 7 行：周一到周六 08:00–17:00，周日不开放。不写库。"""
    return [
        _default_row(lab_id, weekday)
        for weekday in range(1, 8)
    ]


def initialize_lab_schedule(db: Session, lab_id: int):
    """插入默认 7 行。由调用方提交，本函数不 commit。"""
    db.add_all(build_default_schedule(lab_id))


def get_lab_schedule(db: Session, lab_id: int) -> list[LabOpenSchedule]:
    """返回 7 行作息。缺的星期只在内存里用默认值补上，不写库。"""
    rows = (
        db.query(LabOpenSchedule)
        .filter(LabOpenSchedule.lab_id == lab_id)
        .order_by(LabOpenSchedule.weekday)
        .all()
    )
    by_weekday = {row.weekday: row for row in rows}
    return [by_weekday.get(weekday) or _default_row(lab_id, weekday) for weekday in range(1, 8)]


def save_lab_schedule(db: Session, lab_id: int, rows):
    """校验后整体覆盖 7 行，删除和插入同一次提交。"""
    lab = db.query(Lab).filter(Lab.id == lab_id).first()
    if not lab:
        raise BusinessException(message="实验室不存在")
    schedule_rows = _validate_schedule_rows(lab_id, rows)
    try:
        db.query(LabOpenSchedule).filter(LabOpenSchedule.lab_id == lab_id).delete(
            synchronize_session=False
        )
        db.add_all(schedule_rows)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise BusinessException(message="作息保存冲突，请刷新后重试")
    except Exception:
        db.rollback()
        raise
    return get_lab_schedule(db, lab_id)


def _build_open_status(lab, weekday, schedule, closure) -> OpenStatus:
    """闭馆优先于星期作息。不判断实验室整间开关。"""
    if closure:
        return OpenStatus(
            is_open=False,
            reason_code="LAB_CLOSED_TEMP",
            message=f"该实验室当天临时闭馆：{closure.reason}",
            closure_reason=closure.reason,
        )
    if schedule is None:
        schedule = _default_row(lab.id, weekday)
    if schedule.is_open == 0:
        return OpenStatus(
            is_open=False,
            reason_code="LAB_NOT_OPEN_TODAY",
            message="该实验室当天不开放",
        )
    return OpenStatus(
        is_open=True,
        open_time=schedule.open_time,
        close_time=schedule.close_time,
    )


def resolve_open_statuses(db: Session, labs, date: str) -> dict[int, OpenStatus]:
    """一次查出多间实验室在某一天的开放状态。"""
    if not labs:
        return {}
    if not is_valid_date(date):
        raise BusinessException(message="日期格式应为 YYYY-MM-DD")
    weekday = parse_date(date).isoweekday()
    lab_ids = [lab.id for lab in labs]
    schedules = (
        db.query(LabOpenSchedule)
        .filter(
            LabOpenSchedule.lab_id.in_(lab_ids),
            LabOpenSchedule.weekday == weekday,
        )
        .all()
    )
    schedule_map = {row.lab_id: row for row in schedules}
    closures = (
        db.query(LabClosure)
        .filter(LabClosure.lab_id.in_(lab_ids), LabClosure.date == date)
        .all()
    )
    closure_map = {row.lab_id: row for row in closures}
    return {
        lab.id: _build_open_status(
            lab, weekday, schedule_map.get(lab.id), closure_map.get(lab.id)
        )
        for lab in labs
    }


def resolve_open_status(db: Session, lab: Lab, date: str) -> OpenStatus:
    """闭馆优先于星期作息。不判断实验室整间开关。"""
    if not is_valid_date(date):
        raise BusinessException(message="日期格式应为 YYYY-MM-DD")
    weekday = parse_date(date).isoweekday()
    closure = (
        db.query(LabClosure)
        .filter(LabClosure.lab_id == lab.id, LabClosure.date == date)
        .first()
    )
    schedule = (
        db.query(LabOpenSchedule)
        .filter(
            LabOpenSchedule.lab_id == lab.id,
            LabOpenSchedule.weekday == weekday,
        )
        .first()
    )
    return _build_open_status(lab, weekday, schedule, closure)


def ensure_lab_open(db: Session, lab: Lab, date: str, start_time: str, end_time: str):
    """不开放或超出当天时段时抛业务异常。"""
    status = resolve_open_status(db, lab, date)
    if not status.is_open:
        raise BusinessException(message=status.message)
    if start_time < status.open_time or end_time > status.close_time:
        raise BusinessException(
            message=f"预约时间需在当天开放时段 {status.open_time}–{status.close_time} 内"
        )


def create_closure(db: Session, admin: User, lab_id: int, date: str, reason: str) -> int:
    """登记闭馆，并取消该日尚未开始的待审核/已通过申请。同一事务。"""
    lab = db.query(Lab).filter(Lab.id == lab_id).first()
    if not lab:
        raise BusinessException(message="实验室不存在")
    if not is_valid_date(date):
        raise BusinessException(message="日期格式应为 YYYY-MM-DD")
    if date < today_str():
        raise BusinessException(message="闭馆日期不能早于今天")
    reason = (reason or "").strip()
    if not reason:
        raise BusinessException(message="闭馆原因不能为空")
    if len(reason) > 255:
        raise BusinessException(message="闭馆原因不能超过 255 个字")
    existed = (
        db.query(LabClosure)
        .filter(LabClosure.lab_id == lab_id, LabClosure.date == date)
        .first()
    )
    if existed:
        raise BusinessException(message="该实验室当天已登记闭馆")

    closure = LabClosure(
        lab_id=lab_id,
        date=date,
        reason=reason,
        created_by=admin.id,
    )
    try:
        db.add(closure)
        db.flush()
        cancelled = _cancel_not_started(db, lab_id, date, reason)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise BusinessException(message="该实验室当天已登记闭馆")
    except Exception:
        db.rollback()
        raise
    return cancelled


def get_closure_page_list(
    db: Session,
    page: int,
    page_size: int,
    lab_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
):
    """闭馆分页列表。日期非法时拒绝，并带出实验室名和登记人。"""
    if date_from and not is_valid_date(date_from):
        raise BusinessException(message="日期格式应为 YYYY-MM-DD")
    if date_to and not is_valid_date(date_to):
        raise BusinessException(message="日期格式应为 YYYY-MM-DD")
    query = db.query(LabClosure).options(
        selectinload(LabClosure.lab),
        selectinload(LabClosure.creator),
    )
    if lab_id:
        query = query.filter(LabClosure.lab_id == lab_id)
    if date_from:
        query = query.filter(LabClosure.date >= date_from)
    if date_to:
        query = query.filter(LabClosure.date <= date_to)
    total = query.count()
    items = (
        query.order_by(LabClosure.date.desc(), LabClosure.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    result = []
    for item in items:
        row = LabClosureResponse.model_validate(item)
        row.lab_name = item.lab.name if item.lab else None
        row.creator_name = item.creator.name if item.creator else None
        result.append(row)
    return PageResponse(list=result, total=total)


def fill_today_open_info(db: Session, labs, responses):
    """为实验室列表/详情批量填充今日开放信息，固定 2 次查询。"""
    if not labs:
        return
    today = today_str()
    weekday = parse_date(today).isoweekday()
    lab_ids = [lab.id for lab in labs]

    schedules = (
        db.query(LabOpenSchedule)
        .filter(
            LabOpenSchedule.lab_id.in_(lab_ids),
            LabOpenSchedule.weekday == weekday,
        )
        .all()
    )
    schedule_map = {row.lab_id: row for row in schedules}

    closures = (
        db.query(LabClosure)
        .filter(
            LabClosure.lab_id.in_(lab_ids),
            LabClosure.date == today,
        )
        .all()
    )
    closure_map = {row.lab_id: row for row in closures}

    for lab, res in zip(labs, responses):
        if lab.status != 1:
            res.is_open_today = False
            continue

        closure = closure_map.get(lab.id)
        if closure:
            res.is_open_today = False
            res.closure_reason_today = closure.reason
            continue

        schedule = schedule_map.get(lab.id)
        if schedule is None:
            is_open = weekday in DEFAULT_OPEN_WEEKDAYS
            open_time = DEFAULT_OPEN_TIME if is_open else None
            close_time = DEFAULT_CLOSE_TIME if is_open else None
        else:
            is_open = bool(schedule.is_open)
            open_time = schedule.open_time
            close_time = schedule.close_time

        res.is_open_today = is_open
        res.open_time_today = open_time
        res.close_time_today = close_time


def delete_closure(db: Session, closure_id: int):
    """硬删除闭馆记录，不恢复已被取消的申请。"""
    closure = db.query(LabClosure).filter(LabClosure.id == closure_id).first()
    if not closure:
        raise BusinessException(message="闭馆记录不存在")
    db.delete(closure)
    db.commit()


def _default_row(lab_id: int, weekday: int) -> LabOpenSchedule:
    open_day = weekday in DEFAULT_OPEN_WEEKDAYS
    return LabOpenSchedule(
        lab_id=lab_id,
        weekday=weekday,
        is_open=1 if open_day else 0,
        open_time=DEFAULT_OPEN_TIME if open_day else None,
        close_time=DEFAULT_CLOSE_TIME if open_day else None,
    )


def _field(row, name):
    if isinstance(row, dict):
        return row.get(name)
    return getattr(row, name)


def _validate_schedule_rows(lab_id: int, rows) -> list[LabOpenSchedule]:
    invalid_weekdays = BusinessException(message="作息必须包含周一到周日共 7 天，且不能重复")
    if rows is None:
        raise invalid_weekdays
    schedule_rows = []
    seen = set()
    for row in rows:
        weekday = _field(row, "weekday")
        is_open = _field(row, "is_open")
        if (
            isinstance(weekday, bool)
            or not isinstance(weekday, int)
            or weekday not in range(1, 8)
            or weekday in seen
        ):
            raise invalid_weekdays
        seen.add(weekday)
        if is_open not in (0, 1):
            raise BusinessException(message="是否开放只能为 0 或 1")
        is_open = int(is_open)
        open_time = _field(row, "open_time")
        close_time = _field(row, "close_time")
        if is_open == 1:
            if not open_time or not close_time:
                raise BusinessException(message="开放日必须填写开始和结束时间")
            if not is_valid_time(open_time) or not is_valid_time(close_time):
                raise BusinessException(message="时间格式应为 HH:MM")
            if open_time >= close_time:
                raise BusinessException(message="开放时间必须早于关闭时间")
        else:
            open_time = None
            close_time = None
        schedule_rows.append(
            LabOpenSchedule(
                lab_id=lab_id,
                weekday=weekday,
                is_open=is_open,
                open_time=open_time,
                close_time=close_time,
            )
        )
    if seen != set(range(1, 8)):
        raise invalid_weekdays
    schedule_rows.sort(key=lambda item: item.weekday)
    return schedule_rows


def _cancel_not_started(db: Session, lab_id: int, date: str, reason: str) -> int:
    now_date = today_str()
    now_time = current_time_str()
    not_started = or_(
        Reservation.date > now_date,
        and_(Reservation.date == now_date, Reservation.start_time > now_time),
    )
    ids = [
        row.id
        for row in db.query(Reservation.id)
        .filter(
            Reservation.lab_id == lab_id,
            Reservation.date == date,
            Reservation.status.in_(OCCUPYING_STATUSES),
            not_started,
        )
        .all()
    ]
    if not ids:
        return 0
    return (
        db.query(Reservation)
        .filter(
            Reservation.id.in_(ids),
            Reservation.status.in_(OCCUPYING_STATUSES),
        )
        .update(
            {
                Reservation.status: ReservationStatus.CANCELLED,
                Reservation.reason: reason,
                Reservation.cancel_source: CancelSource.CLOSURE.value,
            },
            synchronize_session=False,
        )
    )
