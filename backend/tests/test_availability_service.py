import pytest
from sqlalchemy import event

from app.common.exceptions import BusinessException
from app.database import engine
from app.models.lab import Lab
from app.models.lab_schedule import LabClosure
from app.models.reservation import Reservation
from app.models.training import TrainingRecord
from app.models.user import User
from app.schemas.reservation import ReservationCreateRequest
from app.services import reservation_service
from app.services.availability_service import get_availability
from app.services.training_service import get_training_snapshots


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


def add_lab(db, name, capacity=20, status=1, lab_type="shared"):
    item = Lab(
        name=name,
        capacity=capacity,
        status=status,
        type=lab_type,
        open_time="08:00",
        close_time="17:00",
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def request_for(lab, **overrides):
    payload = {
        "lab_id": lab.id,
        "date": "2099-01-01",
        "start_time": "10:00",
        "end_time": "11:00",
        "purpose": "personal",
        "people_count": 1,
        "items": [],
    }
    payload.update(overrides)
    return ReservationCreateRequest(**payload)


def query(db, user, **overrides):
    payload = {
        "date": "2099-01-01",
        "start_time": "10:00",
        "end_time": "11:00",
        "people_count": 1,
    }
    payload.update(overrides)
    return get_availability(db, user, **payload)


def codes(item):
    return [reason.reason_code for reason in item.reasons]


def test_returns_closed_lab_with_only_the_first_hard_block(db, student, make_equipment):
    closed = add_lab(db, "关闭实验室", status=0)
    make_equipment(closed, name="可用设备", quantity=2)
    other = add_student(db, "other")
    reservation_service.create_reservation(db, other, request_for(add_lab(db, "别的实验室")))

    page = query(db, student, lab_id=closed.id)
    assert page.total == 1
    row = page.list[0]
    assert row.available is False
    assert codes(row) == ["LAB_CLOSED"]
    assert row.remaining_seats == 0
    assert row.open_time is None
    assert row.equipments[0].available is True


def test_shared_remaining_and_exclusive_occupied(db, student, shared_lab, exclusive_lab):
    other = add_student(db, "other")
    third = add_student(db, "third")
    reservation_service.create_reservation(
        db, other, request_for(shared_lab, people_count=6)
    )
    reservation_service.create_reservation(db, third, request_for(exclusive_lab))

    page = query(db, student)
    by_id = {item.lab_id: item for item in page.list}
    assert by_id[shared_lab.id].available is True
    assert by_id[shared_lab.id].remaining_seats == 14
    assert by_id[exclusive_lab.id].available is False
    assert by_id[exclusive_lab.id].remaining_seats == 0
    assert codes(by_id[exclusive_lab.id]) == ["LAB_OCCUPIED"]


def test_equipment_quantity_and_maintenance(db, student, shared_lab, make_equipment):
    usable = make_equipment(shared_lab, name="示波器", quantity=3)
    broken = make_equipment(shared_lab, name="万用表", quantity=4, status=0)
    other = add_student(db, "other")
    reservation_service.create_reservation(
        db,
        other,
        request_for(shared_lab, items=[{"equipment_id": usable.id, "quantity": 3}]),
    )

    row = query(db, student, lab_id=shared_lab.id).list[0]
    by_name = {item.equipment_name: item for item in row.equipments}
    assert by_name["示波器"].remaining_quantity == 0
    assert by_name["示波器"].available is False
    assert codes(by_name["示波器"]) == ["EQUIPMENT_QUANTITY_NOT_ENOUGH"]
    assert by_name["示波器"].reasons[0].message == "设备「示波器」该时段已无剩余"
    assert by_name["万用表"].maintenance is True
    assert by_name["万用表"].remaining_quantity == 0
    assert codes(by_name["万用表"]) == ["EQUIPMENT_MAINTENANCE"]
    assert broken.id == by_name["万用表"].equipment_id


def test_training_status_follows_the_query_date(db, student, shared_lab, make_equipment):
    laser = make_equipment(shared_lab, name="氦氖激光器", quantity=1)
    laser.require_training = 1
    db.commit()
    db.add(
        TrainingRecord(
            user_id=student.id,
            equipment_id=laser.id,
            passed_at="2099-01-01",
            expires_at="2099-06-30",
            remark="激光安全培训",
            created_by=student.id,
        )
    )
    db.commit()

    valid = query(db, student, lab_id=shared_lab.id, date="2099-03-02").list[0]
    expired = query(db, student, lab_id=shared_lab.id, date="2099-07-01").list[0]
    assert valid.equipments[0].training_status == "valid"
    assert valid.equipments[0].training_expires_at == "2099-06-30"
    assert valid.equipments[0].available is True
    assert expired.equipments[0].training_status == "expired"
    assert expired.equipments[0].available is False
    assert codes(expired.equipments[0]) == ["TRAINING_EXPIRED"]


def test_future_pass_date_counts_as_expired(db, student, make_equipment, shared_lab):
    arm = make_equipment(shared_lab, name="机械臂")
    arm.require_training = 1
    db.commit()
    db.add(
        TrainingRecord(
            user_id=student.id,
            equipment_id=arm.id,
            passed_at="2099-06-01",
            expires_at="2099-12-31",
            created_by=student.id,
        )
    )
    db.commit()
    snapshots = get_training_snapshots(db, student.id, [arm.id], "2099-01-01")
    assert snapshots[arm.id].status.value == "expired"
    assert snapshots[arm.id].expires_at == "2099-12-31"


def test_equipment_keyword_filters_labs_and_devices(db, student, make_equipment):
    optics = add_lab(db, "光学实验室")
    chem = add_lab(db, "化学实验室")
    make_equipment(optics, name="氦氖激光器")
    make_equipment(optics, name="光学平台")
    make_equipment(chem, name="离心机")

    page = query(db, student, equipment_keywords="  激光  ")
    assert page.total == 1
    assert page.list[0].lab_id == optics.id
    assert [item.equipment_name for item in page.list[0].equipments] == ["氦氖激光器"]

    missed = query(db, student, lab_id=optics.id, equipment_keywords="离心")
    assert missed.list == []
    assert missed.total == 0


def test_sort_and_pagination(db, student):
    later = add_lab(db, "后建", capacity=30)
    earlier_small = add_lab(db, "小容量", capacity=10)
    same_remaining = add_lab(db, "同样剩余", capacity=10)
    closed = add_lab(db, "关闭", status=0)

    page = query(db, student, page=1, page_size=2)
    assert page.total == 4
    assert [item.lab_id for item in page.list] == [later.id, earlier_small.id]
    assert [item.remaining_seats for item in page.list] == [30, 10]

    second = query(db, student, page=2, page_size=2)
    assert [item.lab_id for item in second.list] == [same_remaining.id, closed.id]
    assert second.list[0].available is True
    assert second.list[1].available is False

    empty = query(db, student, page=9, page_size=2)
    assert empty.list == []
    assert empty.total == 4


def test_open_hours_keep_conflict_and_capacity_together(db, student, shared_lab):
    other = add_student(db, "other")
    reservation_service.create_reservation(
        db, other, request_for(shared_lab, people_count=15)
    )
    reservation_service.create_reservation(
        db, student, request_for(add_lab(db, "学生已约"))
    )

    row = query(db, student, lab_id=shared_lab.id, people_count=10).list[0]
    assert codes(row) == ["USER_TIME_CONFLICT", "LAB_FULL"]
    assert row.remaining_seats == 5
    assert row.reasons[0].details["conflict_reservation_id"] > 0

    blocked = query(db, student, lab_id=shared_lab.id, start_time="07:00", end_time="08:00")
    assert codes(blocked.list[0]) == ["TIME_OUT_OF_OPEN_HOURS"]
    assert blocked.list[0].remaining_seats == 0
    assert blocked.list[0].open_time == "08:00"
    assert blocked.list[0].close_time == "17:00"


def test_closure_and_closed_weekday_stop_at_the_first_reason(db, student, shared_lab, admin):
    db.add(
        LabClosure(
            lab_id=shared_lab.id,
            date="2099-01-01",
            reason="检修",
            created_by=admin.id,
        )
    )
    db.commit()
    closed = query(db, student, lab_id=shared_lab.id).list[0]
    assert codes(closed) == ["LAB_CLOSED_TEMP"]
    assert closed.open_time is None
    assert closed.reasons[0].details == {"closure_reason": "检修"}

    sunday = query(db, student, lab_id=shared_lab.id, date="2099-01-04").list[0]
    assert codes(sunday) == ["LAB_NOT_OPEN_TODAY"]
    assert sunday.remaining_seats == 0


def test_create_failure_uses_the_same_reason_code(db, student, shared_lab, make_equipment):
    other = add_student(db, "other")
    reservation_service.create_reservation(
        db, other, request_for(shared_lab, people_count=15)
    )
    with pytest.raises(BusinessException) as full:
        reservation_service.create_reservation(
            db, student, request_for(shared_lab, people_count=10)
        )
    looked_up = query(db, student, lab_id=shared_lab.id, people_count=10).list[0]
    assert full.value.reason_code == "LAB_FULL"
    assert looked_up.reasons[0].reason_code == full.value.reason_code
    assert looked_up.reasons[0].message == full.value.message

    laser = make_equipment(shared_lab, name="氦氖激光器")
    laser.require_training = 1
    db.commit()
    with pytest.raises(BusinessException) as training:
        reservation_service.create_reservation(
            db,
            student,
            request_for(
                shared_lab,
                date="2099-01-02",
                items=[{"equipment_id": laser.id, "quantity": 1}],
            ),
        )
    equipment_row = query(
        db,
        student,
        lab_id=shared_lab.id,
        date="2099-01-02",
    ).list[0].equipments[0]
    assert training.value.reason_code == "TRAINING_MISSING"
    assert equipment_row.reasons[0].reason_code == training.value.reason_code
    assert equipment_row.reasons[0].message == training.value.message


def test_request_over_capacity_uses_capacity_reason(db, student, shared_lab):
    with pytest.raises(BusinessException) as error:
        reservation_service.create_reservation(
            db, student, request_for(shared_lab, people_count=25)
        )
    assert error.value.reason_code == "CAPACITY_EXCEEDED"
    assert error.value.message == "申请 25 人，超过实验室容量 20"
    row = query(db, student, lab_id=shared_lab.id, people_count=25).list[0]
    assert codes(row) == ["CAPACITY_EXCEEDED"]
    assert row.reasons[0].message == error.value.message


@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({"date": "2026-6-1"}, "日期格式应为 YYYY-MM-DD"),
        ({"start_time": "9:00"}, "时间格式应为 HH:MM"),
        ({"date": "2020-01-01"}, "预约日期不能小于当前的日期"),
        ({"end_time": "10:00"}, "预约的结束时间不能小于开始时间"),
        ({"people_count": 0}, "人数必须大于 0"),
        ({"lab_id": 99999}, "实验室不存在"),
    ],
)
def test_request_validation(db, student, kwargs, message):
    with pytest.raises(BusinessException) as error:
        query(db, student, **kwargs)
    assert error.value.message == message


def test_today_start_before_now_is_rejected(db, student, frozen_now):
    with pytest.raises(BusinessException) as error:
        query(
            db,
            student,
            date="2026-06-01",
            start_time="11:00",
            end_time="12:00",
        )
    assert error.value.message == "预约开始时间不能小于当前的时间"


def test_query_count_does_not_grow_with_labs(db, student, make_equipment):
    def build(count):
        for index in range(count):
            lab = add_lab(db, f"批量{count}-{index}", capacity=12)
            item = make_equipment(lab, name=f"设备{count}-{index}")
            item.require_training = 1
            db.commit()
            db.add(
                Reservation(
                    user_id=student.id,
                    lab_id=lab.id,
                    date="2099-02-02",
                    start_time="09:00",
                    end_time="10:00",
                    purpose="personal",
                    people_count=1,
                    status=0,
                )
            )
            db.commit()

    def count_selects(lab_count):
        statements = []

        def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().lower().startswith("select"):
                statements.append(statement)

        event.listen(engine, "before_cursor_execute", before_cursor_execute)
        try:
            query(db, student, date="2099-02-02", lab_keywords=f"批量{lab_count}-")
        finally:
            event.remove(engine, "before_cursor_execute", before_cursor_execute)
        return len(statements)

    build(2)
    smaller = count_selects(2)
    build(4)
    larger = count_selects(4)
    # 实验室/设备/开放状态/占用/同人冲突/培训/爽约计数：与实验室数量无关
    assert smaller == larger == 9
