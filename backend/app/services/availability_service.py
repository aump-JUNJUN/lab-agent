from collections import defaultdict

from sqlalchemy.orm import Session, selectinload

from app.common.enums import OCCUPYING_STATUSES, LabType, TrainingStatus
from app.common.exceptions import BusinessException
from app.common.response import PageResponse
from app.models.equipment import Equipment
from app.models.lab import Lab
from app.models.reservation import Reservation
from app.models.user import User
from app.schemas.availability import EquipmentAvailability, LabAvailability, ReasonItem
from app.services import (
    lab_schedule_service,
    no_show_service,
    reservation_rules,
    training_service,
)
from app.services.reservation_rules import RuleIssue
from app.utils.datetime_utils import current_time_str, is_valid_date, is_valid_time, today_str


def get_availability(
    db: Session,
    current_user: User,
    *,
    date: str,
    start_time: str,
    end_time: str,
    people_count: int = 1,
    lab_id: int | None = None,
    lab_keywords: str | None = None,
    equipment_keywords: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> PageResponse:
    """按日期、时段和人数返回实验室与设备能不能约，以及原因。"""
    _validate_request(date, start_time, end_time, people_count)
    page = max(page, 1)
    page_size = min(max(page_size, 1), 100)
    lab_keywords = (lab_keywords or "").strip() or None
    equipment_keywords = (equipment_keywords or "").strip() or None

    labs = _query_labs(db, lab_id, lab_keywords)
    if not labs:
        if lab_id is not None:
            raise BusinessException(message="实验室不存在")
        return PageResponse(list=[], total=0)

    lab_ids = [lab.id for lab in labs]
    equipments = _query_equipments(db, lab_ids, equipment_keywords)
    if equipment_keywords:
        matched_lab_ids = {equipment.lab_id for equipment in equipments}
        labs = [lab for lab in labs if lab.id in matched_lab_ids]
        if not labs:
            return PageResponse(list=[], total=0)
        lab_ids = [lab.id for lab in labs]

    no_show_issue = reservation_rules.no_show_limit_issue(
        no_show_service.get_no_show_count(db, current_user.id)
    )
    if no_show_issue:
        return _blocked_by_no_show(labs, no_show_issue, page, page_size)

    equipment_by_lab = defaultdict(list)
    for equipment in equipments:
        if equipment.lab_id in lab_ids:
            equipment_by_lab[equipment.lab_id].append(equipment)

    open_status_map = lab_schedule_service.resolve_open_statuses(db, labs, date)
    overlaps_by_lab, occupied_people, occupied_qty = _load_overlaps(
        db, lab_ids, date, start_time, end_time
    )
    user_conflict = _load_user_conflict(
        db, current_user.id, date, start_time, end_time
    )
    training_ids = [
        equipment.id for equipment in equipments if equipment.require_training
    ]
    training_map = training_service.get_training_snapshots(
        db, current_user.id, training_ids, date
    )

    results = [
        _build_lab(
            lab=lab,
            open_status=open_status_map[lab.id],
            start_time=start_time,
            end_time=end_time,
            people_count=people_count,
            overlaps=overlaps_by_lab.get(lab.id, []),
            occupied_people=occupied_people.get(lab.id, 0),
            occupied_qty=occupied_qty.get(lab.id, {}),
            equipments=equipment_by_lab.get(lab.id, []),
            user_conflict=user_conflict,
            training_map=training_map,
        )
        for lab in labs
    ]
    results.sort(key=lambda item: (not item.available, -item.remaining_seats, item.lab_id))
    total = len(results)
    start = (page - 1) * page_size
    return PageResponse(list=results[start : start + page_size], total=total)


def _blocked_by_no_show(
    labs,
    issue: RuleIssue,
    page: int,
    page_size: int,
) -> PageResponse:
    results = [
        LabAvailability(
            lab_id=lab.id,
            lab_name=lab.name,
            lab_type=lab.type,
            capacity=lab.capacity,
            available=False,
            remaining_seats=0,
            open_time=None,
            close_time=None,
            reasons=[_to_reason(issue)],
            equipments=[],
        )
        for lab in labs
    ]
    total = len(results)
    start = (page - 1) * page_size
    return PageResponse(list=results[start : start + page_size], total=total)


def _validate_request(date: str, start_time: str, end_time: str, people_count: int):
    if not is_valid_date(date):
        raise BusinessException(message="日期格式应为 YYYY-MM-DD")
    if not is_valid_time(start_time) or not is_valid_time(end_time):
        raise BusinessException(message="时间格式应为 HH:MM")
    if date < today_str():
        raise BusinessException(message="预约日期不能小于当前的日期")
    if end_time <= start_time:
        raise BusinessException(message="预约的结束时间不能小于开始时间")
    if date == today_str() and start_time < current_time_str():
        raise BusinessException(message="预约开始时间不能小于当前的时间")
    if people_count < 1:
        raise BusinessException(message="人数必须大于 0")


def _query_labs(db: Session, lab_id: int | None, lab_keywords: str | None):
    query = db.query(Lab)
    if lab_id is not None:
        query = query.filter(Lab.id == lab_id)
    if lab_keywords:
        query = query.filter(Lab.name.ilike(f"%{lab_keywords}%"))
    return query.order_by(Lab.id).all()


def _query_equipments(db: Session, lab_ids: list[int], equipment_keywords: str | None):
    query = db.query(Equipment).filter(Equipment.lab_id.in_(lab_ids))
    if equipment_keywords:
        query = query.filter(Equipment.name.ilike(f"%{equipment_keywords}%"))
    return query.order_by(Equipment.id).all()


def _load_overlaps(db: Session, lab_ids, date: str, start_time: str, end_time: str):
    rows = (
        db.query(Reservation)
        .options(selectinload(Reservation.items))
        .filter(
            Reservation.lab_id.in_(lab_ids),
            Reservation.date == date,
            Reservation.status.in_(OCCUPYING_STATUSES),
            Reservation.start_time < end_time,
            Reservation.end_time > start_time,
        )
        .all()
    )
    overlaps_by_lab = defaultdict(list)
    occupied_people = defaultdict(int)
    occupied_qty = defaultdict(lambda: defaultdict(int))
    for row in rows:
        overlaps_by_lab[row.lab_id].append(row)
        occupied_people[row.lab_id] += row.people_count
        for item in row.items:
            occupied_qty[row.lab_id][item.equipment_id] += item.quantity
    return overlaps_by_lab, occupied_people, occupied_qty


def _load_user_conflict(db: Session, user_id: int, date: str, start_time: str, end_time: str):
    return (
        db.query(Reservation)
        .filter(
            Reservation.user_id == user_id,
            Reservation.date == date,
            Reservation.status.in_(OCCUPYING_STATUSES),
            Reservation.start_time < end_time,
            Reservation.end_time > start_time,
        )
        .order_by(Reservation.id)
        .first()
    )


def _build_lab(
    lab,
    open_status,
    start_time,
    end_time,
    people_count,
    overlaps,
    occupied_people,
    occupied_qty,
    equipments,
    user_conflict,
    training_map,
) -> LabAvailability:
    reasons = []
    remaining_seats = 0
    open_time = close_time = None

    if lab.status != 1:
        reasons.append(reservation_rules.lab_status_issue(lab))
    else:
        capacity_issue = reservation_rules.lab_capacity_config_issue(lab, people_count)
        if capacity_issue:
            reasons.append(capacity_issue)
        else:
            open_issue = reservation_rules.open_status_issue(
                open_status, start_time, end_time
            )
            if open_issue:
                reasons.append(open_issue)
                if open_status.is_open:
                    open_time = open_status.open_time
                    close_time = open_status.close_time
            else:
                open_time = open_status.open_time
                close_time = open_status.close_time
                conflict_issue = reservation_rules.user_conflict_issue(user_conflict)
                if conflict_issue:
                    reasons.append(conflict_issue)
                occupancy_issue = reservation_rules.lab_occupancy_issue(
                    lab, people_count, len(overlaps), occupied_people
                )
                if occupancy_issue:
                    reasons.append(occupancy_issue)
                if lab.type == LabType.EXCLUSIVE.value:
                    remaining_seats = 0 if overlaps else lab.capacity
                else:
                    remaining_seats = max(lab.capacity - occupied_people, 0)

    equipment_rows = [
        _build_equipment(
            equipment,
            occupied_qty.get(equipment.id, 0),
            training_map.get(equipment.id),
        )
        for equipment in equipments
    ]
    equipment_rows.sort(
        key=lambda item: (not item.available, -item.remaining_quantity, item.equipment_id)
    )
    return LabAvailability(
        lab_id=lab.id,
        lab_name=lab.name,
        lab_type=lab.type,
        capacity=lab.capacity,
        available=not reasons,
        remaining_seats=remaining_seats,
        open_time=open_time,
        close_time=close_time,
        reasons=[_to_reason(issue) for issue in reasons],
        equipments=equipment_rows,
    )


def _build_equipment(equipment, occupied_qty, snapshot) -> EquipmentAvailability:
    maintenance = equipment.status != 1
    remaining = 0 if maintenance else max(equipment.quantity - occupied_qty, 0)
    if not equipment.require_training:
        training_status = TrainingStatus.NOT_REQUIRED
        training_expires_at = None
    elif snapshot is None:
        training_status = TrainingStatus.MISSING
        training_expires_at = None
    else:
        training_status = snapshot.status
        training_expires_at = snapshot.expires_at

    reasons = []
    if maintenance:
        reasons.append(reservation_rules.equipment_maintenance_issue(equipment))
    else:
        quantity_issue = reservation_rules.equipment_quantity_issue(equipment, occupied_qty)
        if quantity_issue:
            reasons.append(quantity_issue)
    training_problem = reservation_rules.training_issue(
        equipment, training_status, training_expires_at
    )
    if training_problem:
        reasons.append(training_problem)

    return EquipmentAvailability(
        equipment_id=equipment.id,
        equipment_name=equipment.name,
        require_training=bool(equipment.require_training),
        maintenance=maintenance,
        remaining_quantity=remaining,
        available=not reasons and remaining >= 1,
        training_status=training_status.value,
        training_expires_at=training_expires_at,
        reasons=[_to_reason(issue) for issue in reasons],
    )


def _to_reason(issue: RuleIssue) -> ReasonItem:
    return ReasonItem(
        reason_code=issue.reason_code,
        message=issue.message,
        details=issue.details,
    )
