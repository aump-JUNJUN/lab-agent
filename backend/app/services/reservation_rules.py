from dataclasses import dataclass, field
from typing import Any

from app.common.enums import (
    NO_SHOW_LIMIT,
    NO_SHOW_WINDOW_DAYS,
    LabType,
    ReasonCode,
    TrainingStatus,
)
from app.models.equipment import Equipment
from app.models.lab import Lab
from app.models.reservation import Reservation
from app.services.lab_schedule_service import OpenStatus


@dataclass(frozen=True)
class RuleIssue:
    reason_code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


def lab_status_issue(lab: Lab) -> RuleIssue | None:
    if lab.status != 1:
        return RuleIssue(ReasonCode.LAB_CLOSED.value, "实验室已关闭")
    return None


def lab_capacity_config_issue(lab: Lab, people_count: int) -> RuleIssue | None:
    if lab.capacity <= 0:
        return RuleIssue(
            ReasonCode.CAPACITY_EXCEEDED.value,
            "实验室容量未配置，无法预约",
            {"capacity": 0, "requested": people_count},
        )
    return None


def equipment_maintenance_issue(equipment: Equipment) -> RuleIssue | None:
    if equipment.status != 1:
        return RuleIssue(
            ReasonCode.EQUIPMENT_MAINTENANCE.value,
            f"设备「{equipment.name}」正在维修",
            {"equipment_id": equipment.id, "equipment_name": equipment.name},
        )
    return None


def open_status_issue(
    status: OpenStatus, start_time: str, end_time: str
) -> RuleIssue | None:
    if not status.is_open:
        if status.reason_code == "LAB_CLOSED_TEMP":
            return RuleIssue(
                ReasonCode.LAB_CLOSED_TEMP.value,
                status.message,
                {"closure_reason": status.closure_reason},
            )
        return RuleIssue(
            ReasonCode.LAB_NOT_OPEN_TODAY.value,
            status.message or "该实验室当天不开放",
        )
    if start_time < status.open_time or end_time > status.close_time:
        return RuleIssue(
            ReasonCode.TIME_OUT_OF_OPEN_HOURS.value,
            f"预约时间需在当天开放时段 {status.open_time}–{status.close_time} 内",
            {"open_time": status.open_time, "close_time": status.close_time},
        )
    return None


def user_conflict_issue(conflict: Reservation | None) -> RuleIssue | None:
    if conflict:
        return RuleIssue(
            ReasonCode.USER_TIME_CONFLICT.value,
            "该时段你已有其他申请",
            {"conflict_reservation_id": conflict.id},
        )
    return None


def lab_occupancy_issue(
    lab: Lab,
    people_count: int,
    overlap_count: int,
    occupied_people: int,
) -> RuleIssue | None:
    if lab.type == LabType.EXCLUSIVE.value:
        if overlap_count > 0:
            return RuleIssue(
                ReasonCode.LAB_OCCUPIED.value,
                "该实验室为独占实验室，该时段已有申请",
            )
        return None

    remaining = max(lab.capacity - occupied_people, 0)
    if people_count > lab.capacity:
        return RuleIssue(
            ReasonCode.CAPACITY_EXCEEDED.value,
            f"申请 {people_count} 人，超过实验室容量 {lab.capacity}",
            {"capacity": lab.capacity, "requested": people_count},
        )
    if remaining < people_count:
        return RuleIssue(
            ReasonCode.LAB_FULL.value,
            f"该时段实验室剩余座位不足，还剩 {remaining} 个座位",
            {"remaining": remaining, "requested": people_count},
        )
    return None


def equipment_quantity_issue(
    equipment: Equipment,
    occupied_qty: int,
    requested: int | None = None,
) -> RuleIssue | None:
    remaining = max(equipment.quantity - occupied_qty, 0)

    if requested is None:
        if remaining <= 0:
            return RuleIssue(
                ReasonCode.EQUIPMENT_QUANTITY_NOT_ENOUGH.value,
                f"设备「{equipment.name}」该时段已无剩余",
                {
                    "equipment_id": equipment.id,
                    "equipment_name": equipment.name,
                    "remaining": 0,
                },
            )
        return None

    if occupied_qty + requested > equipment.quantity:
        return RuleIssue(
            ReasonCode.EQUIPMENT_QUANTITY_NOT_ENOUGH.value,
            f"设备「{equipment.name}」该时段剩余数量不足，还剩 {remaining} 台",
            {
                "equipment_id": equipment.id,
                "equipment_name": equipment.name,
                "remaining": remaining,
                "requested": requested,
            },
        )
    return None


def no_show_limit_issue(no_show_count: int) -> RuleIssue | None:
    if no_show_count >= NO_SHOW_LIMIT:
        return RuleIssue(
            ReasonCode.NO_SHOW_LIMIT.value,
            f"近 {NO_SHOW_WINDOW_DAYS} 天内未核销爽约已达 {NO_SHOW_LIMIT} 次，暂时不能预约",
            {"no_show_count": no_show_count, "limit": NO_SHOW_LIMIT},
        )
    return None


def training_issue(
    equipment: Equipment,
    status: TrainingStatus,
    expires_at: str | None,
) -> RuleIssue | None:
    if status == TrainingStatus.MISSING:
        return RuleIssue(
            ReasonCode.TRAINING_MISSING.value,
            f"设备「{equipment.name}」需要安全培训，你还没有培训记录",
            {"equipment_id": equipment.id, "equipment_name": equipment.name},
        )
    if status == TrainingStatus.EXPIRED:
        suffix = f"（最近有效期至 {expires_at}）" if expires_at else ""
        return RuleIssue(
            ReasonCode.TRAINING_EXPIRED.value,
            f"设备「{equipment.name}」的培训已过期{suffix}",
            {
                "equipment_id": equipment.id,
                "equipment_name": equipment.name,
                "expires_at": expires_at,
            },
        )
    return None
