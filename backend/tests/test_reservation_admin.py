import pytest

from app.common.exceptions import BusinessException
from app.database import SessionLocal
from app.models.reservation import Reservation
from app.models.user import User
from app.services import reservation_service
from tests.test_reservation_pipeline import add_student, create


def test_reject_without_reason(db, student, make_request):
    create(db, student, make_request())
    item = db.query(Reservation).one()
    with pytest.raises(BusinessException) as error:
        reservation_service.audit_reservation(db, item.id, 2, None)
    assert error.value.message == "拒绝必须填写原因"


def test_reject_with_blank_reason(db, student, make_request):
    create(db, student, make_request())
    item = db.query(Reservation).one()
    with pytest.raises(BusinessException) as error:
        reservation_service.audit_reservation(db, item.id, 2, "   ")
    assert error.value.message == "拒绝必须填写原因"


def test_reject_stores_reason(db, student, make_request):
    create(db, student, make_request())
    item = db.query(Reservation).one()
    reservation_service.audit_reservation(db, item.id, 2, " 教室冲突 ")
    db.refresh(item)
    assert item.status == 2
    assert item.reason == "教室冲突"


def test_approve_ignores_reason(db, student, make_request):
    create(db, student, make_request())
    item = db.query(Reservation).one()
    reservation_service.audit_reservation(db, item.id, 1, "不该留下")
    db.refresh(item)
    assert item.status == 1
    assert item.reason is None


def test_cannot_audit_non_pending_reservation(db, student, make_request):
    create(db, student, make_request())
    item = db.query(Reservation).one()
    reservation_service.audit_reservation(db, item.id, 1, None)
    with pytest.raises(BusinessException) as error:
        reservation_service.audit_reservation(db, item.id, 2, "再拒一次")
    assert error.value.message == "当前状态不支持审核"


@pytest.mark.parametrize("status", [0, 3, 4])
def test_illegal_audit_status_is_rejected(db, student, make_request, status):
    create(db, student, make_request())
    item = db.query(Reservation).one()
    with pytest.raises(BusinessException) as error:
        reservation_service.audit_reservation(db, item.id, status, "原因")
    assert error.value.message == "审核状态错误"


def test_only_pending_own_reservations_can_be_cancelled(db, student, make_request):
    create(db, student, make_request())
    item = db.query(Reservation).one()
    reservation_service.cancel_reservation(db, student, item.id)
    assert item.status == 3
    assert item.cancel_source == "student"
    for value in (1, 2, 3):
        item.status = value
        db.commit()
        with pytest.raises(BusinessException):
            reservation_service.cancel_reservation(db, student, item.id)
        assert item.status == value
    item.status = 0
    db.commit()
    other = User(id=student.id + 1, username="ghost", password="unused", name="ghost", role="student", status=1)
    with pytest.raises(BusinessException) as error:
        reservation_service.cancel_reservation(db, other, item.id)
    assert error.value.code == 403
    assert item.status == 0


def test_expire_scan_marks_past_pending_as_expired(db, student, shared_lab, monkeypatch, frozen_now):
    item = Reservation(
        user_id=student.id,
        lab_id=shared_lab.id,
        date="2026-06-01",
        start_time="08:00",
        end_time="11:00",
        purpose="personal",
        people_count=1,
        status=0,
    )
    db.add(item)
    db.commit()
    item_id = item.id
    monkeypatch.setattr(reservation_service, "SessionLocal", lambda: db)
    reservation_service.expire_pending_reservations()
    fresh = SessionLocal()
    try:
        assert fresh.get(Reservation, item_id).status == 4
    finally:
        fresh.close()


def test_expire_scan_keeps_future_pending(db, student, shared_lab, monkeypatch, frozen_now):
    item = Reservation(
        user_id=student.id,
        lab_id=shared_lab.id,
        date="2099-01-01",
        start_time="10:00",
        end_time="11:00",
        purpose="personal",
        people_count=1,
        status=0,
    )
    db.add(item)
    db.commit()
    item_id = item.id
    monkeypatch.setattr(reservation_service, "SessionLocal", lambda: db)
    reservation_service.expire_pending_reservations()
    fresh = SessionLocal()
    try:
        assert fresh.get(Reservation, item_id).status == 0
    finally:
        fresh.close()


def test_expire_scan_keeps_approved_reservation_after_end(db, student, shared_lab, monkeypatch, frozen_now):
    item = Reservation(
        user_id=student.id,
        lab_id=shared_lab.id,
        date="2026-05-31",
        start_time="10:00",
        end_time="11:00",
        purpose="personal",
        people_count=1,
        status=1,
    )
    db.add(item)
    db.commit()
    item_id = item.id
    monkeypatch.setattr(reservation_service, "SessionLocal", lambda: db)
    reservation_service.expire_pending_reservations()
    fresh = SessionLocal()
    try:
        assert fresh.get(Reservation, item_id).status == 1
    finally:
        fresh.close()


def test_list_includes_equipment_name_and_quantity(db, admin, student, make_request, equipment):
    create(db, student, make_request(items=[{"equipment_id": equipment.id, "quantity": 2}]))
    page = reservation_service.get_reservation_page_list(db, admin, 1, 10, None)
    assert page.total == 1
    detail = page.list[0].items[0]
    assert detail.equipment_name == equipment.name
    assert detail.quantity == 2


def test_shared_remaining_seats_include_this_reservation(db, admin, student, make_request):
    other = add_student(db, "other")
    create(db, student, make_request(people_count=10))
    create(db, other, make_request(people_count=5, start_time="10:30", end_time="11:30"))
    page = reservation_service.get_reservation_page_list(db, admin, 1, 10, 0)
    assert {row.remaining_seats for row in page.list} == {5}


def test_exclusive_remaining_seats_are_zero(db, admin, student, exclusive_lab, make_request):
    create(db, student, make_request(lab_id=exclusive_lab.id))
    page = reservation_service.get_reservation_page_list(db, admin, 1, 10, 0)
    assert page.list[0].remaining_seats == 0


def test_non_occupying_reservation_has_no_remaining_seats(db, admin, student, make_request):
    create(db, student, make_request())
    item = db.query(Reservation).one()
    reservation_service.audit_reservation(db, item.id, 2, "不通过")
    page = reservation_service.get_reservation_page_list(db, admin, 1, 10, None)
    assert page.list[0].status == 2
    assert page.list[0].remaining_seats is None


def test_student_only_sees_own_reservations(db, student, make_request):
    other = add_student(db, "other")
    create(db, student, make_request())
    create(db, other, make_request(date="2099-01-02"))
    page = reservation_service.get_reservation_page_list(db, student, 1, 10, None)
    assert page.total == 1
    assert page.list[0].user_id == student.id
