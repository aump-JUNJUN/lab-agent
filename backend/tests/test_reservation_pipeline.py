import pytest

from app.common.exceptions import BusinessException
from app.models.reservation import Reservation, ReservationItem
from app.models.user import User
from app.services import reservation_service


def expect_message(fn, message):
    with pytest.raises(BusinessException) as error:
        fn()
    assert error.value.message == message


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


def create(db, user, request):
    reservation_service.create_reservation(db, user, request)


@pytest.mark.parametrize("purpose", ["class", "graduation", "research"])
def test_course_required_for_teaching_purposes(db, student, make_request, purpose):
    expect_message(
        lambda: create(db, student, make_request(purpose=purpose)),
        "该用途下必须填写课程/课题",
    )


def test_blank_course_counts_as_missing(db, student, make_request):
    expect_message(
        lambda: create(db, student, make_request(purpose="class", course="  ")),
        "该用途下必须填写课程/课题",
    )


def test_personal_allows_empty_course(db, student, make_request):
    create(db, student, make_request(course=None))
    assert db.query(Reservation).count() == 1


def test_duplicate_equipment_is_rejected(db, student, make_request, equipment):
    expect_message(
        lambda: create(
            db,
            student,
            make_request(
                items=[
                    {"equipment_id": equipment.id, "quantity": 1},
                    {"equipment_id": equipment.id, "quantity": 1},
                ]
            ),
        ),
        f"设备「{equipment.name}」重复选择",
    )


@pytest.mark.parametrize("end_time", ["10:00", "09:00"])
def test_end_time_must_be_after_start(db, student, make_request, end_time):
    expect_message(
        lambda: create(db, student, make_request(end_time=end_time)),
        "预约的结束时间不能小于开始时间",
    )


def test_past_date_is_rejected(db, student, make_request, frozen_now):
    expect_message(
        lambda: create(db, student, make_request(date="2026-05-31")),
        "预约日期不能小于当前的日期",
    )


def test_same_day_start_before_now_is_rejected(db, student, make_request, frozen_now):
    expect_message(
        lambda: create(
            db,
            student,
            make_request(date="2026-06-01", start_time="11:00", end_time="12:00"),
        ),
        "预约开始时间不能小于当前的时间",
    )


@pytest.mark.parametrize(
    "mutate,message",
    [
        ("missing", "实验室不存在"),
        ("closed", "实验室已关闭"),
        ("capacity", "实验室容量未配置，无法预约"),
    ],
)
def test_lab_must_be_open_and_configured(db, student, shared_lab, make_request, mutate, message):
    lab_id = 99999
    if mutate == "closed":
        shared_lab.status = 0
        db.commit()
        lab_id = shared_lab.id
    elif mutate == "capacity":
        shared_lab.capacity = 0
        db.commit()
        lab_id = shared_lab.id
    expect_message(
        lambda: create(db, student, make_request(lab_id=lab_id)),
        message,
    )


def test_missing_equipment_is_rejected(db, student, make_request):
    expect_message(
        lambda: create(
            db, student, make_request(items=[{"equipment_id": 99999, "quantity": 1}])
        ),
        "实验室设备不存在",
    )


def test_equipment_under_repair_is_rejected(db, student, shared_lab, make_request, make_equipment):
    broken = make_equipment(shared_lab, name="万用表", status=0)
    expect_message(
        lambda: create(
            db,
            student,
            make_request(items=[{"equipment_id": broken.id, "quantity": 1}]),
        ),
        "设备「万用表」正在维修",
    )


def test_equipment_from_another_lab_is_rejected(
    db, student, shared_lab, exclusive_lab, make_request, make_equipment
):
    foreign = make_equipment(exclusive_lab, name="机械臂")
    expect_message(
        lambda: create(
            db,
            student,
            make_request(items=[{"equipment_id": foreign.id, "quantity": 1}]),
        ),
        "设备「机械臂」不属于所选实验室",
    )


def test_start_before_open_time_is_rejected(db, student, make_request):
    expect_message(
        lambda: create(
            db, student, make_request(start_time="07:00", end_time="08:00")
        ),
        "预约时间需在当天开放时段 08:00–17:00 内",
    )


def test_end_after_close_time_is_rejected(db, student, make_request):
    expect_message(
        lambda: create(
            db, student, make_request(start_time="17:00", end_time="19:00")
        ),
        "预约时间需在当天开放时段 08:00–17:00 内",
    )


def test_same_person_cannot_book_another_lab_in_the_same_slot(
    db, student, shared_lab, exclusive_lab, make_request
):
    create(db, student, make_request())
    expect_message(
        lambda: create(db, student, make_request(lab_id=exclusive_lab.id)),
        "该时段你已有其他申请",
    )


def test_touching_time_ranges_do_not_conflict(db, student, make_request):
    create(db, student, make_request())
    create(db, student, make_request(start_time="11:00", end_time="12:00"))
    assert db.query(Reservation).count() == 2


@pytest.mark.parametrize("status", [2, 3, 4])
def test_inactive_own_reservation_does_not_block(db, student, shared_lab, make_request, status):
    db.add(
        Reservation(
            user_id=student.id,
            lab_id=shared_lab.id,
            date="2099-01-01",
            start_time="10:00",
            end_time="11:00",
            purpose="personal",
            people_count=1,
            status=status,
        )
    )
    db.commit()
    create(db, student, make_request())
    assert db.query(Reservation).count() == 2


def test_shared_lab_rejects_when_seats_are_short(db, student, shared_lab, make_request):
    other = add_student(db, "other")
    create(db, other, make_request(people_count=10))
    expect_message(
        lambda: create(db, student, make_request(people_count=11)),
        "该时段实验室剩余座位不足，还剩 10 个座位",
    )


def test_shared_lab_accepts_exact_remaining_seats(db, student, make_request):
    other = add_student(db, "other")
    create(db, other, make_request(people_count=10))
    create(db, student, make_request(people_count=10))
    assert db.query(Reservation).count() == 2


def test_exclusive_lab_rejects_any_overlap(db, student, exclusive_lab, make_request):
    other = add_student(db, "other")
    create(db, other, make_request(lab_id=exclusive_lab.id, people_count=1))
    expect_message(
        lambda: create(db, student, make_request(lab_id=exclusive_lab.id)),
        "该实验室为独占实验室，该时段已有申请",
    )


def test_exclusive_lab_allows_non_overlapping_slot(db, student, exclusive_lab, make_request):
    other = add_student(db, "other")
    create(db, other, make_request(lab_id=exclusive_lab.id))
    create(
        db,
        student,
        make_request(lab_id=exclusive_lab.id, start_time="11:00", end_time="12:00"),
    )
    assert db.query(Reservation).count() == 2


def test_equipment_quantity_rejects_when_short(db, student, make_request, equipment):
    other = add_student(db, "other")
    create(db, other, make_request(items=[{"equipment_id": equipment.id, "quantity": 2}]))
    expect_message(
        lambda: create(
            db, student, make_request(items=[{"equipment_id": equipment.id, "quantity": 2}])
        ),
        f"设备「{equipment.name}」该时段剩余数量不足，还剩 1 台",
    )


def test_equipment_quantity_accepts_remaining_one(db, student, make_request, equipment):
    other = add_student(db, "other")
    create(db, other, make_request(items=[{"equipment_id": equipment.id, "quantity": 2}]))
    create(db, student, make_request(items=[{"equipment_id": equipment.id, "quantity": 1}]))
    assert db.query(Reservation).count() == 2


def test_successful_reservation_is_stored(db, student, make_request, equipment):
    create(
        db,
        student,
        make_request(
            purpose="class",
            course="高等数学",
            people_count=4,
            items=[{"equipment_id": equipment.id, "quantity": 2}],
        ),
    )
    saved = db.query(Reservation).one()
    assert saved.status == 0
    assert saved.purpose == "class"
    assert saved.people_count == 4
    assert saved.course == "高等数学"
    assert len(saved.items) == 1
    assert saved.items[0].equipment_id == equipment.id
    assert saved.items[0].quantity == 2


def test_reservation_without_items_has_no_detail_rows(db, student, make_request):
    create(db, student, make_request(items=[]))
    assert db.query(ReservationItem).count() == 0
