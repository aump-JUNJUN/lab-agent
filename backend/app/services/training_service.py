from dataclasses import dataclass

from sqlalchemy import or_
from sqlalchemy.orm import Session, selectinload

from app.common.enums import TrainingStatus
from app.common.exceptions import BusinessException
from app.common.response import PageResponse
from app.models.equipment import Equipment
from app.models.training import TrainingRecord
from app.models.user import User
from app.schemas.training import (
    TrainingCreateRequest,
    TrainingResponse,
    TrainingUpdateRequest,
)
from app.utils.datetime_utils import is_valid_date, today_str


@dataclass(frozen=True)
class TrainingSnapshot:
    status: TrainingStatus
    expires_at: str | None = None


def get_training_snapshots(
    db: Session,
    user_id: int,
    equipment_ids: list[int],
    date: str,
) -> dict[int, TrainingSnapshot]:
    """按查询日期计算培训状态。请求的设备都会有一条快照。"""
    if not is_valid_date(date):
        raise BusinessException(message="日期格式应为 YYYY-MM-DD")
    unique_ids = list(dict.fromkeys(equipment_ids))
    if not unique_ids:
        return {}

    records = (
        db.query(TrainingRecord)
        .filter(
            TrainingRecord.user_id == user_id,
            TrainingRecord.equipment_id.in_(unique_ids),
        )
        .all()
    )
    grouped: dict[int, list[TrainingRecord]] = {equipment_id: [] for equipment_id in unique_ids}
    for record in records:
        grouped[record.equipment_id].append(record)

    snapshots = {}
    for equipment_id, rows in grouped.items():
        if not rows:
            snapshots[equipment_id] = TrainingSnapshot(TrainingStatus.MISSING)
            continue
        covered = [row for row in rows if row.passed_at <= date <= row.expires_at]
        if covered:
            snapshots[equipment_id] = TrainingSnapshot(
                TrainingStatus.VALID,
                max(row.expires_at for row in covered),
            )
        else:
            snapshots[equipment_id] = TrainingSnapshot(
                TrainingStatus.EXPIRED,
                max(row.expires_at for row in rows),
            )
    return snapshots


def _validate_dates(passed_at: str, expires_at: str):
    if not is_valid_date(passed_at):
        raise BusinessException(message="通过日期格式应为 YYYY-MM-DD")
    if not is_valid_date(expires_at):
        raise BusinessException(message="失效日期格式应为 YYYY-MM-DD")
    if passed_at > expires_at:
        raise BusinessException(message="通过日期不能晚于失效日期")


def _normalize_remark(remark: str | None) -> str | None:
    remark = (remark or "").strip()
    if len(remark) > 255:
        raise BusinessException(message="备注不能超过 255 个字")
    return remark or None


def _record_status(record: TrainingRecord, date: str) -> TrainingStatus:
    if record.passed_at <= date <= record.expires_at:
        return TrainingStatus.VALID
    return TrainingStatus.EXPIRED


def _to_response(record: TrainingRecord, today: str) -> TrainingResponse:
    res = TrainingResponse.model_validate(record)
    res.user_name = record.user.name if record.user else None
    res.creator_name = record.creator.name if record.creator else None
    if record.equipment:
        res.equipment_name = record.equipment.name
        res.lab_id = record.equipment.lab_id
        res.lab_name = record.equipment.lab.name if record.equipment.lab else None
        res.require_training = bool(record.equipment.require_training)
    res.status = _record_status(record, today).value
    return res


def _load_training_relations():
    return (
        selectinload(TrainingRecord.user),
        selectinload(TrainingRecord.creator),
        selectinload(TrainingRecord.equipment).selectinload(Equipment.lab),
    )


def get_my_training_page_list(db: Session, user: User, page: int, page_size: int):
    page = max(page, 1)
    page_size = min(max(page_size, 1), 100)
    query = (
        db.query(TrainingRecord)
        .options(*_load_training_relations())
        .filter(TrainingRecord.user_id == user.id)
    )
    total = query.count()
    rows = (
        query.order_by(TrainingRecord.expires_at.desc(), TrainingRecord.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    today = today_str()
    return PageResponse(list=[_to_response(row, today) for row in rows], total=total)


def get_training_page_list(
    db: Session,
    page: int,
    page_size: int,
    user_id: int | None = None,
    equipment_id: int | None = None,
    status: str | None = None,
):
    page = max(page, 1)
    page_size = min(max(page_size, 1), 100)
    status = (status or "").strip() or None
    if status not in (None, TrainingStatus.VALID.value, TrainingStatus.EXPIRED.value):
        raise BusinessException(message="培训状态只能是 valid 或 expired")

    query = db.query(TrainingRecord).options(*_load_training_relations())
    if user_id is not None:
        query = query.filter(TrainingRecord.user_id == user_id)
    if equipment_id is not None:
        query = query.filter(TrainingRecord.equipment_id == equipment_id)

    today = today_str()
    if status == TrainingStatus.VALID.value:
        query = query.filter(
            TrainingRecord.passed_at <= today,
            TrainingRecord.expires_at >= today,
        )
    elif status == TrainingStatus.EXPIRED.value:
        query = query.filter(
            or_(
                TrainingRecord.passed_at > today,
                TrainingRecord.expires_at < today,
            )
        )

    total = query.count()
    rows = (
        query.order_by(TrainingRecord.expires_at.desc(), TrainingRecord.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    return PageResponse(list=[_to_response(row, today) for row in rows], total=total)


def create_training(db: Session, admin: User, data: TrainingCreateRequest):
    user = db.query(User).filter(User.id == data.user_id).first()
    if not user:
        raise BusinessException(message="用户不存在")
    equipment = db.query(Equipment).filter(Equipment.id == data.equipment_id).first()
    if not equipment:
        raise BusinessException(message="设备不存在")
    _validate_dates(data.passed_at, data.expires_at)
    record = TrainingRecord(
        user_id=data.user_id,
        equipment_id=data.equipment_id,
        passed_at=data.passed_at,
        expires_at=data.expires_at,
        remark=_normalize_remark(data.remark),
        created_by=admin.id,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return _to_response(record, today_str())


def update_training(db: Session, training_id: int, data: TrainingUpdateRequest):
    record = db.query(TrainingRecord).filter(TrainingRecord.id == training_id).first()
    if not record:
        raise BusinessException(message="培训记录不存在")
    payload = data.model_dump(exclude_none=True)
    passed_at = payload.get("passed_at", record.passed_at)
    expires_at = payload.get("expires_at", record.expires_at)
    _validate_dates(passed_at, expires_at)
    record.passed_at = passed_at
    record.expires_at = expires_at
    if "remark" in payload:
        record.remark = _normalize_remark(payload["remark"])
    db.commit()
    db.refresh(record)
    return _to_response(record, today_str())


def delete_training(db: Session, training_id: int):
    record = db.query(TrainingRecord).filter(TrainingRecord.id == training_id).first()
    if not record:
        raise BusinessException(message="培训记录不存在")
    db.delete(record)
    db.commit()
