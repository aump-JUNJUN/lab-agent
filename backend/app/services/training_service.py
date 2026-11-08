from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.common.enums import TrainingStatus
from app.models.training import TrainingRecord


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
