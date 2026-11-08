import pytest

from app.common.exceptions import BusinessException
from app.models.lab_schedule import LabClosure, LabOpenSchedule
from app.models.reservation import Reservation
from app.schemas.lab import LabCreateRequest
from app.services import lab_schedule_service, lab_service
from tests.test_reservation_pipeline import create, expect_message


def test_default_schedule_opens_monday_through_saturday(db):
    rows = lab_schedule_service.build_default_schedule(1)
    assert [row.weekday for row in rows] == [1, 2, 3, 4, 5, 6, 7]
    for row in rows[:6]:
        assert row.is_open == 1
        assert row.open_time == "08:00"
        assert row.close_time == "17:00"
    assert rows[6].is_open == 0
    assert rows[6].open_time is None
    assert rows[6].close_time is None


def test_create_lab_stores_seven_default_rows(db):
    lab_service.create_lab(db, LabCreateRequest(name="新建实验室", capacity=10))
    rows = db.query(LabOpenSchedule).order_by(LabOpenSchedule.weekday).all()
    assert len(rows) == 7
    assert rows[6].is_open == 0


def test_missing_schedule_uses_default_hours(db, student, make_request):
    expect_message(
        lambda: create(db, student, make_request(date="2099-01-04")),
        "该实验室当天不开放",
    )


def test_closure_cancels_not_started_and_blocks_new_booking(
    db, admin, student, shared_lab, make_request, frozen_now
):
    create(db, student, make_request())
    started = Reservation(
        user_id=student.id,
        lab_id=shared_lab.id,
        date="2026-06-01",
        start_time="11:00",
        end_time="13:00",
        purpose="personal",
        people_count=1,
        status=1,
    )
    db.add(started)
    db.commit()

    cancelled = lab_schedule_service.create_closure(
        db, admin, shared_lab.id, "2099-01-01", "  设备检修  "
    )
    assert cancelled == 1
    future = db.query(Reservation).filter(Reservation.date == "2099-01-01").one()
    assert future.status == 3
    assert future.cancel_source == "closure"
    assert future.reason == "设备检修"
    db.refresh(started)
    assert started.status == 1
    assert started.cancel_source is None

    expect_message(
        lambda: create(db, student, make_request(start_time="14:00", end_time="15:00")),
        "该实验室当天临时闭馆：设备检修",
    )

    closure = db.query(LabClosure).one()
    lab_schedule_service.delete_closure(db, closure.id)
    db.refresh(future)
    assert future.status == 3
    create(db, student, make_request(start_time="14:00", end_time="15:00"))


def test_closure_rejects_blank_reason_and_duplicate(
    db, admin, shared_lab, frozen_now
):
    expect_message(
        lambda: lab_schedule_service.create_closure(db, admin, shared_lab.id, "2099-01-01", "  "),
        "闭馆原因不能为空",
    )
    lab_schedule_service.create_closure(db, admin, shared_lab.id, "2099-01-01", "检修")
    expect_message(
        lambda: lab_schedule_service.create_closure(db, admin, shared_lab.id, "2099-01-01", "再次检修"),
        "该实验室当天已登记闭馆",
    )


def test_save_schedule_replaces_all_seven_rows(db, shared_lab):
    rows = [
        {
            "weekday": weekday,
            "is_open": 0 if weekday == 1 else 1,
            "open_time": None if weekday == 1 else "09:00",
            "close_time": None if weekday == 1 else "12:00",
        }
        for weekday in range(1, 8)
    ]
    lab_schedule_service.save_lab_schedule(db, shared_lab.id, rows)
    saved = lab_schedule_service.get_lab_schedule(db, shared_lab.id)
    assert saved[0].is_open == 0
    assert saved[0].open_time is None
    assert saved[1].open_time == "09:00"
    assert db.query(LabOpenSchedule).filter(LabOpenSchedule.lab_id == shared_lab.id).count() == 7


def test_save_schedule_rejects_open_time_order(db, shared_lab):
    rows = [
        {
            "weekday": weekday,
            "is_open": 1,
            "open_time": "10:00",
            "close_time": "09:00",
        }
        for weekday in range(1, 8)
    ]
    with pytest.raises(BusinessException) as error:
        lab_schedule_service.save_lab_schedule(db, shared_lab.id, rows)
    assert error.value.message == "开放时间必须早于关闭时间"


def test_lab_list_shows_default_open_hours_for_today(db, shared_lab, frozen_now):
    page = lab_service.get_lab_page_list(db, 1, 10)
    row = page.list[0]
    assert row.is_open_today is True
    assert row.open_time_today == "08:00"
    assert row.close_time_today == "17:00"
    assert row.closure_reason_today is None


def test_today_closure_overrides_schedule_on_lab_detail(db, admin, shared_lab, frozen_now):
    lab_schedule_service.create_closure(db, admin, shared_lab.id, "2026-06-01", "检修")
    row = lab_service.get_lab(db, shared_lab.id)
    assert row.is_open_today is False
    assert row.closure_reason_today == "检修"
    assert row.open_time_today is None


def test_closed_lab_is_not_open_today(db, shared_lab, frozen_now):
    shared_lab.status = 0
    db.commit()
    row = lab_service.get_lab(db, shared_lab.id)
    assert row.is_open_today is False
    assert row.closure_reason_today is None
