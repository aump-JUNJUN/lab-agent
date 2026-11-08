from app.common.enums import TrainingStatus
from app.models.equipment import Equipment
from app.models.lab import Lab
from app.models.reservation import Reservation
from app.services.lab_schedule_service import OpenStatus
from app.services.reservation_rules import (
    equipment_maintenance_issue,
    equipment_quantity_issue,
    lab_capacity_config_issue,
    lab_occupancy_issue,
    lab_status_issue,
    open_status_issue,
    training_issue,
    user_conflict_issue,
)


def lab(**kwargs):
    item = Lab(name="实验室", capacity=20, status=1, type="shared")
    item.id = 1
    for key, value in kwargs.items():
        setattr(item, key, value)
    return item


def equipment(**kwargs):
    item = Equipment(lab_id=1, name="示波器", quantity=2, status=1)
    item.id = 3
    for key, value in kwargs.items():
        setattr(item, key, value)
    return item


def open_hours():
    return OpenStatus(is_open=True, open_time="08:00", close_time="17:00")


def test_closed_lab_and_unconfigured_capacity():
    closed = lab_status_issue(lab(status=0))
    assert closed.reason_code == "LAB_CLOSED"
    assert closed.message == "实验室已关闭"
    assert closed.details == {}

    missing = lab_capacity_config_issue(lab(capacity=0), 4)
    assert missing.reason_code == "CAPACITY_EXCEEDED"
    assert missing.message == "实验室容量未配置，无法预约"
    assert missing.details == {"capacity": 0, "requested": 4}
    assert lab_capacity_config_issue(lab(), 1) is None


def test_open_status_closure_closed_day_and_time_bounds():
    closure = OpenStatus(
        is_open=False,
        reason_code="LAB_CLOSED_TEMP",
        message="该实验室当天临时闭馆：检修",
        closure_reason="检修",
    )
    issue = open_status_issue(closure, "10:00", "11:00")
    assert issue.reason_code == "LAB_CLOSED_TEMP"
    assert issue.details == {"closure_reason": "检修"}

    closed_day = OpenStatus(
        is_open=False,
        reason_code="LAB_NOT_OPEN_TODAY",
        message="该实验室当天不开放",
    )
    issue = open_status_issue(closed_day, "10:00", "11:00")
    assert issue.reason_code == "LAB_NOT_OPEN_TODAY"
    assert issue.details == {}

    assert open_status_issue(open_hours(), "08:00", "17:00") is None
    late = open_status_issue(open_hours(), "16:00", "18:00")
    assert late.reason_code == "TIME_OUT_OF_OPEN_HOURS"
    assert late.message == "预约时间需在当天开放时段 08:00–17:00 内"
    assert late.details == {"open_time": "08:00", "close_time": "17:00"}


def test_exclusive_and_shared_occupancy():
    exclusive = lab(type="exclusive")
    assert lab_occupancy_issue(exclusive, 1, 0, 0) is None
    occupied = lab_occupancy_issue(exclusive, 1, 1, 1)
    assert occupied.reason_code == "LAB_OCCUPIED"
    assert occupied.details == {}

    shared = lab(capacity=20)
    assert lab_occupancy_issue(shared, 10, 1, 10) is None
    over = lab_occupancy_issue(shared, 25, 0, 0)
    assert over.reason_code == "CAPACITY_EXCEEDED"
    assert over.message == "申请 25 人，超过实验室容量 20"
    assert over.details == {"capacity": 20, "requested": 25}
    full = lab_occupancy_issue(shared, 11, 1, 10)
    assert full.reason_code == "LAB_FULL"
    assert full.message == "该时段实验室剩余座位不足，还剩 10 个座位"
    assert full.details == {"remaining": 10, "requested": 11}


def test_user_conflict_carries_reservation_id():
    conflict = Reservation(
        user_id=1,
        lab_id=1,
        date="2099-01-01",
        start_time="10:00",
        end_time="11:00",
        purpose="personal",
        people_count=1,
        status=0,
    )
    conflict.id = 8
    issue = user_conflict_issue(conflict)
    assert issue.reason_code == "USER_TIME_CONFLICT"
    assert issue.details == {"conflict_reservation_id": 8}
    assert user_conflict_issue(None) is None


def test_equipment_maintenance_and_quantity():
    broken = equipment(status=0, name="万用表")
    issue = equipment_maintenance_issue(broken)
    assert issue.reason_code == "EQUIPMENT_MAINTENANCE"
    assert issue.message == "设备「万用表」正在维修"
    assert issue.details == {"equipment_id": 3, "equipment_name": "万用表"}
    assert equipment_maintenance_issue(equipment()) is None

    none_left = equipment_quantity_issue(equipment(quantity=1), 1)
    assert none_left.reason_code == "EQUIPMENT_QUANTITY_NOT_ENOUGH"
    assert none_left.message == "设备「示波器」该时段已无剩余"
    assert none_left.details["remaining"] == 0
    assert "requested" not in none_left.details
    assert equipment_quantity_issue(equipment(quantity=2), 1) is None

    short = equipment_quantity_issue(equipment(quantity=3), 2, 2)
    assert short.message == "设备「示波器」该时段剩余数量不足，还剩 1 台"
    assert short.details == {
        "equipment_id": 3,
        "equipment_name": "示波器",
        "remaining": 1,
        "requested": 2,
    }


def test_training_statuses():
    item = equipment(name="激光器")
    missing = training_issue(item, TrainingStatus.MISSING, None)
    assert missing.reason_code == "TRAINING_MISSING"
    assert missing.message == "设备「激光器」需要安全培训，你还没有培训记录"
    assert "expires_at" not in missing.details

    expired = training_issue(item, TrainingStatus.EXPIRED, "2026-12-31")
    assert expired.reason_code == "TRAINING_EXPIRED"
    assert expired.message == "设备「激光器」的培训已过期（最近有效期至 2026-12-31）"
    assert expired.details["expires_at"] == "2026-12-31"
    bare = training_issue(item, TrainingStatus.EXPIRED, None)
    assert bare.message == "设备「激光器」的培训已过期"

    assert training_issue(item, TrainingStatus.VALID, "2027-01-01") is None
    assert training_issue(item, TrainingStatus.NOT_REQUIRED, None) is None
