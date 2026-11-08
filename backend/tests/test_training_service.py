import asyncio
import json

import pytest
from sqlalchemy import event, text

from app.common.exceptions import BusinessException, bussiness_excpetion_hadler
from app.database import engine
from app.models.training import TrainingRecord
from app.models.user import User
from app.schemas.equipment import EquipmentCreateRequest, EquipmentUpdateRequest
from app.schemas.reservation import ReservationCreateRequest
from app.schemas.training import TrainingCreateRequest, TrainingUpdateRequest
from app.services import equipment_service, reservation_service, training_service
from app.services.training_service import TrainingStatus


def add_student(db, username):
    user = User(
        username=username,
        password="unused",
        name=username,
        role="student",
        status=1,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def render(exc: BusinessException):
    response = asyncio.run(bussiness_excpetion_hadler(None, exc))
    return json.loads(response.body)


def training_request(user, equipment, **overrides):
    payload = {
        "user_id": user.id,
        "equipment_id": equipment.id,
        "passed_at": "2026-01-01",
        "expires_at": "2026-12-31",
        "remark": "安全培训",
    }
    payload.update(overrides)
    return TrainingCreateRequest(**payload)


def test_structured_error_body_includes_reason_and_empty_details():
    structured = render(
        BusinessException(
            message="设备「氦氖激光器」需要安全培训，你还没有培训记录",
            reason_code="TRAINING_MISSING",
            details={"equipment_id": 10, "equipment_name": "氦氖激光器"},
        )
    )
    assert structured["code"] == 500
    assert structured["data"]["reason_code"] == "TRAINING_MISSING"
    assert structured["data"]["details"]["equipment_name"] == "氦氖激光器"

    empty_details = render(
        BusinessException(message="实验室已关闭", reason_code="LAB_CLOSED")
    )
    assert empty_details["data"] == {"reason_code": "LAB_CLOSED", "details": {}}

    plain = render(BusinessException(message="实验室不存在"))
    assert plain["message"] == "实验室不存在"
    assert plain["data"] is None


def test_snapshot_covers_edges_and_multiple_records(db, student, shared_lab, make_equipment):
    assert training_service.get_training_snapshots(db, student.id, [], "2026-06-01") == {}
    with pytest.raises(BusinessException) as error:
        training_service.get_training_snapshots(db, student.id, [1], "2026-6-1")
    assert error.value.message == "日期格式应为 YYYY-MM-DD"

    missing_item = make_equipment(shared_lab, name="没有记录")
    missing = training_service.get_training_snapshots(
        db, student.id, [missing_item.id], "2026-06-01"
    )
    assert missing[missing_item.id].status == TrainingStatus.MISSING
    assert missing[missing_item.id].expires_at is None

    def add(equipment_id, passed_at, expires_at):
        db.add(
            TrainingRecord(
                user_id=student.id,
                equipment_id=equipment_id,
                passed_at=passed_at,
                expires_at=expires_at,
                created_by=student.id,
            )
        )

    same_day_item = make_equipment(shared_lab, name="当天有效")
    add(same_day_item.id, "2026-06-01", "2026-06-01")
    db.commit()
    same_day = training_service.get_training_snapshots(
        db, student.id, [same_day_item.id], "2026-06-01"
    )
    assert same_day[same_day_item.id].status == TrainingStatus.VALID
    assert same_day[same_day_item.id].expires_at == "2026-06-01"

    several = make_equipment(shared_lab, name="多条记录")
    add(several.id, "2026-01-01", "2026-03-01")
    add(several.id, "2026-05-01", "2026-08-01")
    add(several.id, "2026-09-01", "2027-01-01")
    db.commit()
    covered = training_service.get_training_snapshots(
        db, student.id, [several.id], "2026-06-01"
    )
    assert covered[several.id].status == TrainingStatus.VALID
    assert covered[several.id].expires_at == "2026-08-01"

    expired = training_service.get_training_snapshots(
        db, student.id, [several.id], "2028-01-01"
    )
    assert expired[several.id].status == TrainingStatus.EXPIRED
    assert expired[several.id].expires_at == "2027-01-01"


def test_create_update_and_delete_training(db, admin, student, shared_lab, make_equipment):
    laser = make_equipment(shared_lab, name="氦氖激光器")
    created = training_service.create_training(db, admin, training_request(student, laser))
    assert created.user_name == student.name
    assert created.equipment_name == "氦氖激光器"
    assert created.lab_name == shared_lab.name
    assert created.creator_name == admin.name
    assert created.remark == "安全培训"

    again = training_service.create_training(
        db, admin, training_request(student, laser, remark="补登")
    )
    assert again.id != created.id

    updated = training_service.update_training(
        db, created.id, TrainingUpdateRequest(expires_at="2027-06-01")
    )
    assert updated.passed_at == "2026-01-01"
    assert updated.expires_at == "2027-06-01"
    assert updated.remark == "安全培训"

    cleared = training_service.update_training(
        db, created.id, TrainingUpdateRequest(remark="  ")
    )
    assert cleared.remark is None

    kept = training_service.update_training(
        db, created.id, TrainingUpdateRequest(remark=None, passed_at="2026-02-01")
    )
    assert kept.remark is None
    assert kept.passed_at == "2026-02-01"

    with pytest.raises(BusinessException) as crossed:
        training_service.update_training(
            db, created.id, TrainingUpdateRequest(passed_at="2028-01-01")
        )
    assert crossed.value.message == "通过日期不能晚于失效日期"

    training_service.delete_training(db, again.id)
    with pytest.raises(BusinessException) as missing:
        training_service.delete_training(db, again.id)
    assert missing.value.message == "培训记录不存在"


@pytest.mark.parametrize(
    "overrides,message",
    [
        ({"user_id": 99999}, "用户不存在"),
        ({"equipment_id": 99999}, "设备不存在"),
        ({"passed_at": "2026-6-1"}, "通过日期格式应为 YYYY-MM-DD"),
        ({"expires_at": "2026/12/31"}, "失效日期格式应为 YYYY-MM-DD"),
        ({"passed_at": "2027-01-02", "expires_at": "2027-01-01"}, "通过日期不能晚于失效日期"),
        ({"remark": "超" * 256}, "备注不能超过 255 个字"),
    ],
)
def test_create_training_rejects_bad_input(
    db, admin, student, shared_lab, make_equipment, overrides, message
):
    laser = make_equipment(shared_lab, name=f"设备{message}")
    payload = training_request(student, laser, **overrides)
    if "equipment_id" not in overrides:
        payload = training_request(student, laser, **overrides)
    with pytest.raises(BusinessException) as error:
        training_service.create_training(db, admin, payload)
    assert error.value.message == message


def test_training_lists_filter_by_owner_and_today(db, admin, student, shared_lab, make_equipment, frozen_now):
    other = add_student(db, "other")
    laser = make_equipment(shared_lab, name="激光器")
    arm = make_equipment(shared_lab, name="机械臂")
    training_service.create_training(
        db,
        admin,
        training_request(student, laser, passed_at="2026-06-01", expires_at="2026-06-01"),
    )
    training_service.create_training(
        db,
        admin,
        training_request(student, arm, passed_at="2026-01-01", expires_at="2026-05-31"),
    )
    training_service.create_training(
        db,
        admin,
        training_request(other, laser, passed_at="2026-06-02", expires_at="2026-12-01"),
    )

    mine = training_service.get_my_training_page_list(db, student, 1, 10)
    assert mine.total == 2
    assert {item.equipment_name for item in mine.list} == {"激光器", "机械臂"}
    assert all(item.user_id == student.id for item in mine.list)

    valid = training_service.get_training_page_list(db, 1, 10, status="valid")
    assert [item.equipment_name for item in valid.list] == ["激光器"]
    assert valid.list[0].status == "valid"
    assert valid.list[0].lab_name == shared_lab.name

    expired = training_service.get_training_page_list(
        db, 1, 10, user_id=student.id, equipment_id=arm.id, status="expired"
    )
    assert expired.total == 1
    assert expired.list[0].status == "expired"

    with pytest.raises(BusinessException) as error:
        training_service.get_training_page_list(db, 1, 10, status="missing")
    assert error.value.message == "培训状态只能是 valid 或 expired"

    page = training_service.get_training_page_list(db, 2, 1)
    assert page.total == 3
    assert len(page.list) == 1
    empty = training_service.get_training_page_list(db, 9, 1)
    assert empty.list == []
    assert empty.total == 3


def test_training_list_query_count_stays_flat(db, admin, student, shared_lab, make_equipment):
    def count_selects(size):
        statements = []

        def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().lower().startswith("select"):
                statements.append(statement)

        event.listen(engine, "before_cursor_execute", before_cursor_execute)
        try:
            training_service.get_training_page_list(db, 1, size)
        finally:
            event.remove(engine, "before_cursor_execute", before_cursor_execute)
        return len(statements)

    for index in range(2):
        item = make_equipment(shared_lab, name=f"批量设备{index}")
        training_service.create_training(db, admin, training_request(student, item))
    smaller = count_selects(10)
    for index in range(2, 4):
        item = make_equipment(shared_lab, name=f"批量设备{index}")
        training_service.create_training(db, admin, training_request(student, item))
    larger = count_selects(10)
    assert smaller == larger


def test_equipment_require_training_and_delete_cleanup(db, admin, student, shared_lab, make_equipment):
    created = equipment_service.create_equipment(
        db,
        EquipmentCreateRequest(
            lab_id=shared_lab.id,
            name="须培训离心机",
            quantity=1,
            require_training=True,
        ),
    )
    assert created.require_training is True

    updated = equipment_service.update_equipment(
        db, created.id, EquipmentUpdateRequest(require_training=False)
    )
    assert updated.require_training is False

    plain = make_equipment(shared_lab, name="只挂培训的设备")
    training_service.create_training(db, admin, training_request(student, plain))
    equipment_service.delete_equipment(db, plain.id)
    assert db.query(TrainingRecord).filter(TrainingRecord.equipment_id == plain.id).count() == 0

    used = make_equipment(shared_lab, name="已被预约的设备")
    training_service.create_training(db, admin, training_request(student, used))
    reservation_service.create_reservation(
        db,
        student,
        ReservationCreateRequest(
            lab_id=shared_lab.id,
            date="2099-01-01",
            start_time="10:00",
            end_time="11:00",
            purpose="personal",
            people_count=1,
            items=[{"equipment_id": used.id, "quantity": 1}],
        ),
    )
    db.execute(text("PRAGMA foreign_keys=ON"))
    with pytest.raises(BusinessException) as error:
        equipment_service.delete_equipment(db, used.id)
    assert error.value.message == "设备已被预约引用，无法删除"
    assert db.query(TrainingRecord).filter(TrainingRecord.equipment_id == used.id).count() == 1


def test_reservation_returns_training_reason_codes(db, student, shared_lab, make_equipment, admin):
    laser = make_equipment(shared_lab, name="氦氖激光器")
    laser.require_training = 1
    db.commit()
    request = ReservationCreateRequest(
        lab_id=shared_lab.id,
        date="2099-01-01",
        start_time="10:00",
        end_time="11:00",
        purpose="personal",
        people_count=1,
        items=[{"equipment_id": laser.id, "quantity": 1}],
    )
    with pytest.raises(BusinessException) as missing:
        reservation_service.create_reservation(db, student, request)
    body = render(missing.value)
    assert body["data"]["reason_code"] == "TRAINING_MISSING"
    assert body["data"]["details"]["equipment_id"] == laser.id

    training_service.create_training(
        db,
        admin,
        training_request(
            student, laser, passed_at="2099-01-01", expires_at="2099-12-31", remark=None
        ),
    )
    reservation_service.create_reservation(db, student, request)

    later = ReservationCreateRequest(
        lab_id=shared_lab.id,
        date="2100-01-01",
        start_time="10:00",
        end_time="11:00",
        purpose="personal",
        people_count=1,
        items=[{"equipment_id": laser.id, "quantity": 1}],
    )
    with pytest.raises(BusinessException) as expired:
        reservation_service.create_reservation(db, student, later)
    assert render(expired.value)["data"]["reason_code"] == "TRAINING_EXPIRED"
