import importlib.util
import inspect
from datetime import datetime
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import update

from app.common.enums import ReservationStatus
from app.common.exceptions import BusinessException
from app.dependencies.auth import get_current_user
from app.models.reservation import Reservation
from app.models.user import User
from app.schemas.reservation import CheckOutReservationRequest
from app.services import reservation_service


def _load_reservation_api():
    path = Path(__file__).resolve().parents[1] / "app" / "api" / "reservation.py"
    spec = importlib.util.spec_from_file_location("phase4_checkout_reservation", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


reservation_api = _load_reservation_api()


def freeze(monkeypatch, moment):
    monkeypatch.setattr(reservation_service, "current_datetime", lambda: moment)
    monkeypatch.setattr(
        reservation_service,
        "today_str",
        lambda: moment.strftime("%Y-%m-%d"),
    )


class _SessionProxy:
    """复用测试 Session，但忽略扫描函数里的 close()。"""

    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        return getattr(self._session, name)

    def close(self):
        return None


def use_test_session(monkeypatch, db):
    monkeypatch.setattr(reservation_service, "SessionLocal", lambda: _SessionProxy(db))


def add_reservation(
    db,
    user,
    lab,
    *,
    date="2026-11-10",
    start_time="09:00",
    end_time="10:00",
    status=ReservationStatus.IN_USE,
    check_in_time=None,
    check_out_time=None,
    usage_note=None,
    auto_closed=0,
):
    item = Reservation(
        user_id=user.id,
        lab_id=lab.id,
        date=date,
        start_time=start_time,
        end_time=end_time,
        purpose="personal",
        people_count=1,
        status=status,
        check_in_time=check_in_time,
        check_out_time=check_out_time,
        usage_note=usage_note,
        auto_closed=auto_closed,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def fresh(db, item_id):
    db.expire_all()
    return db.get(Reservation, item_id)


def test_check_out_time_boundaries(db, student, shared_lab, monkeypatch):
    cases = [
        (datetime(2026, 11, 10, 9, 59, 59), True),
        (datetime(2026, 11, 10, 10, 0, 0), True),
        (datetime(2026, 11, 10, 12, 0, 0), True),
        (datetime(2026, 11, 10, 12, 0, 1), False),
    ]
    for moment, ok in cases:
        item = add_reservation(db, student, shared_lab)
        freeze(monkeypatch, moment)
        if ok:
            reservation_service.check_out_reservation(db, student, item.id, "ok")
            saved = fresh(db, item.id)
            assert saved.status == ReservationStatus.COMPLETED
            assert saved.check_out_time == moment
            assert saved.usage_note == "ok"
            assert saved.auto_closed == 0
        else:
            with pytest.raises(BusinessException) as error:
                reservation_service.check_out_reservation(db, student, item.id)
            assert error.value.message == "已超过签退时限，系统将自动结束"
            assert fresh(db, item.id).status == ReservationStatus.IN_USE


def test_check_out_permission_status_and_note(db, student, shared_lab, monkeypatch):
    other = User(
        username="other2",
        password="unused",
        name="other2",
        role="student",
        status=1,
    )
    db.add(other)
    db.commit()
    freeze(monkeypatch, datetime(2026, 11, 10, 10, 0, 0))

    item = add_reservation(db, student, shared_lab)
    with pytest.raises(BusinessException) as denied:
        reservation_service.check_out_reservation(db, other, item.id)
    assert denied.value.message == "无权限"
    assert denied.value.code == 403

    with pytest.raises(BusinessException) as missing:
        reservation_service.check_out_reservation(db, student, 99999)
    assert missing.value.message == "预约记录不存在"

    closed = add_reservation(
        db,
        student,
        shared_lab,
        status=ReservationStatus.COMPLETED,
        auto_closed=1,
        usage_note=reservation_service.AUTO_CLOSE_NOTE,
    )
    with pytest.raises(BusinessException) as closed_error:
        reservation_service.check_out_reservation(db, student, closed.id)
    assert closed_error.value.message == "预约已超时自动结束"

    blank = add_reservation(db, student, shared_lab)
    reservation_service.check_out_reservation(db, student, blank.id, "   ")
    assert fresh(db, blank.id).usage_note is None

    long_note = "a" * 256
    too_long = add_reservation(db, student, shared_lab)
    with pytest.raises(BusinessException) as note_error:
        reservation_service.check_out_reservation(db, student, too_long.id, long_note)
    assert note_error.value.message == "使用备注不能超过 255 个字"

    exact = add_reservation(db, student, shared_lab)
    reservation_service.check_out_reservation(db, student, exact.id, "b" * 255)
    assert fresh(db, exact.id).usage_note == "b" * 255


@pytest.mark.parametrize("status", [0, 1, 2, 3, 4, 6, 7])
def test_check_out_rejects_status_other_than_in_use(
    db, student, shared_lab, monkeypatch, status
):
    item = add_reservation(db, student, shared_lab, status=status, auto_closed=0)
    freeze(monkeypatch, datetime(2026, 11, 10, 10, 0, 0))
    with pytest.raises(BusinessException) as error:
        reservation_service.check_out_reservation(db, student, item.id)
    assert error.value.message == "当前状态无法签退"


def test_repeat_check_out_keeps_first_time(db, student, shared_lab, monkeypatch):
    item = add_reservation(db, student, shared_lab)
    first = datetime(2026, 11, 10, 10, 0, 0)
    freeze(monkeypatch, first)
    reservation_service.check_out_reservation(db, student, item.id, "first")
    freeze(monkeypatch, datetime(2026, 11, 10, 10, 30, 0))
    with pytest.raises(BusinessException) as error:
        reservation_service.check_out_reservation(db, student, item.id, "second")
    assert error.value.message == "当前状态无法签退"
    saved = fresh(db, item.id)
    assert saved.check_out_time == first
    assert saved.usage_note == "first"


def test_check_out_loses_when_auto_close_wins(db, student, shared_lab, monkeypatch):
    """模拟签退与自动收口的条件更新竞争；不是真实 MySQL/InnoDB 行锁。"""
    item = add_reservation(db, student, shared_lab)
    freeze(monkeypatch, datetime(2026, 11, 10, 10, 0, 0))
    real_execute = db.execute
    flipped = {"done": False}

    def execute(statement, *args, **kwargs):
        if not flipped["done"] and "check_out_time" in str(statement):
            flipped["done"] = True
            real_execute(
                update(Reservation)
                .where(Reservation.id == item.id)
                .values(
                    status=ReservationStatus.COMPLETED,
                    auto_closed=1,
                    usage_note=reservation_service.AUTO_CLOSE_NOTE,
                )
            )
        return real_execute(statement, *args, **kwargs)

    monkeypatch.setattr(db, "execute", execute)
    with pytest.raises(BusinessException) as error:
        reservation_service.check_out_reservation(db, student, item.id, "mine")
    assert error.value.message == "预约已超时自动结束"
    saved = fresh(db, item.id)
    assert saved.check_out_time is None
    assert saved.auto_closed == 1
    assert saved.usage_note == reservation_service.AUTO_CLOSE_NOTE


def test_auto_close_scan_rules(db, student, shared_lab, monkeypatch):
    # end=10:00 → 截止 12:00；当前 11:59:59 还不能收口
    too_early = add_reservation(db, student, shared_lab, date="2026-11-10", end_time="10:00")
    # end=09:00 → 截止 11:00；当前 11:59:59 应收口
    due = add_reservation(db, student, shared_lab, date="2026-11-10", end_time="09:00")
    future = add_reservation(db, student, shared_lab, date="2026-11-11", end_time="09:00")
    freeze(monkeypatch, datetime(2026, 11, 10, 11, 59, 59))
    use_test_session(monkeypatch, db)

    reservation_service.auto_close_overdue_reservations()

    assert fresh(db, too_early.id).status == ReservationStatus.IN_USE
    closed = fresh(db, due.id)
    assert closed.status == ReservationStatus.COMPLETED
    assert closed.auto_closed == 1
    assert closed.check_out_time is None
    assert closed.usage_note == reservation_service.AUTO_CLOSE_NOTE
    assert fresh(db, future.id).status == ReservationStatus.IN_USE

    reservation_service.auto_close_overdue_reservations()
    assert fresh(db, due.id).usage_note == reservation_service.AUTO_CLOSE_NOTE


def test_auto_close_does_not_overwrite_user_checkout(db, student, shared_lab, monkeypatch):
    item = add_reservation(
        db,
        student,
        shared_lab,
        date="2026-11-10",
        end_time="09:00",
        status=ReservationStatus.COMPLETED,
        check_out_time=datetime(2026, 11, 10, 9, 30, 0),
        usage_note="user note",
        auto_closed=0,
    )
    freeze(monkeypatch, datetime(2026, 11, 10, 12, 0, 1))
    use_test_session(monkeypatch, db)
    reservation_service.auto_close_overdue_reservations()
    saved = fresh(db, item.id)
    assert saved.check_out_time == datetime(2026, 11, 10, 9, 30, 0)
    assert saved.usage_note == "user note"
    assert saved.auto_closed == 0


def test_no_show_scan_rules(db, student, shared_lab, monkeypatch):
    within = add_reservation(
        db,
        student,
        shared_lab,
        date="2026-11-10",
        start_time="09:00",
        end_time="10:00",
        status=ReservationStatus.APPROVED,
    )
    overdue = add_reservation(
        db,
        student,
        shared_lab,
        date="2026-11-10",
        start_time="08:00",
        end_time="09:00",
        status=ReservationStatus.APPROVED,
    )
    checked_in = add_reservation(
        db,
        student,
        shared_lab,
        date="2026-11-10",
        start_time="08:00",
        end_time="09:00",
        status=ReservationStatus.IN_USE,
        check_in_time=datetime(2026, 11, 10, 8, 5, 0),
    )
    future = add_reservation(
        db,
        student,
        shared_lab,
        date="2026-11-11",
        start_time="08:00",
        end_time="09:00",
        status=ReservationStatus.APPROVED,
    )
    freeze(monkeypatch, datetime(2026, 11, 10, 9, 0, 0))
    use_test_session(monkeypatch, db)

    reservation_service.mark_no_show_reservations()

    assert fresh(db, within.id).status == ReservationStatus.APPROVED
    assert fresh(db, overdue.id).status == ReservationStatus.NO_SHOW
    assert fresh(db, checked_in.id).status == ReservationStatus.IN_USE
    assert fresh(db, future.id).status == ReservationStatus.APPROVED

    reservation_service.mark_no_show_reservations()
    assert fresh(db, overdue.id).check_in_time is None


def test_no_show_loses_when_check_in_wins(db, student, shared_lab, monkeypatch):
    """模拟爽约扫描与签到的条件更新竞争；不是真实 MySQL/InnoDB 行锁。"""
    item = add_reservation(
        db,
        student,
        shared_lab,
        date="2026-11-10",
        start_time="08:00",
        end_time="09:00",
        status=ReservationStatus.APPROVED,
    )
    freeze(monkeypatch, datetime(2026, 11, 10, 9, 0, 0))
    use_test_session(monkeypatch, db)

    real_execute = db.execute
    flipped = {"done": False}

    def execute(statement, *args, **kwargs):
        if not flipped["done"]:
            flipped["done"] = True
            real_execute(
                update(Reservation)
                .where(Reservation.id == item.id)
                .values(
                    status=ReservationStatus.IN_USE,
                    check_in_time=datetime(2026, 11, 10, 8, 10, 0),
                )
            )
        return real_execute(statement, *args, **kwargs)

    monkeypatch.setattr(db, "execute", execute)
    reservation_service.mark_no_show_reservations()
    saved = fresh(db, item.id)
    assert saved.status == ReservationStatus.IN_USE
    assert saved.check_in_time is not None


def test_check_out_route_success_and_forbidden(db, student, admin, shared_lab, monkeypatch):
    item = add_reservation(db, student, shared_lab)
    freeze(monkeypatch, datetime(2026, 11, 10, 10, 0, 0))
    body = reservation_api.check_out_reservation(
        item.id, CheckOutReservationRequest(usage_note="done"), student, db
    )
    assert body.code == 200
    assert body.data is None
    assert fresh(db, item.id).status == ReservationStatus.COMPLETED

    empty_body_item = add_reservation(db, student, shared_lab)
    empty = reservation_api.check_out_reservation(empty_body_item.id, None, student, db)
    assert empty.code == 200
    assert fresh(db, empty_body_item.id).usage_note is None

    other = add_reservation(db, student, shared_lab)
    with pytest.raises(BusinessException) as denied:
        reservation_api.check_out_reservation(other.id, None, admin, db)
    assert denied.value.code == 403

    with pytest.raises(HTTPException) as unauthorized:
        get_current_user("not-a-token", db)
    assert unauthorized.value.status_code == 401

    signature = inspect.signature(reservation_api.check_out_reservation)
    assert signature.parameters["reservation_id"].annotation is int
    assert signature.parameters["current_user"].default.dependency is get_current_user

    put_paths = [
        route.path
        for route in reservation_api.router.routes
        if "PUT" in getattr(route, "methods", set())
    ]
    assert "/reservation/{reservation_id}/check-out" in put_paths
    assert put_paths.index("/reservation/{reservation_id}/check-in") < put_paths.index(
        "/reservation/{reservation_id}/check-out"
    )


def test_main_starts_reservation_scan():
    source = (
        Path(__file__).resolve().parents[1] / "app" / "main.py"
    ).read_text(encoding="utf-8")
    assert "run_reservation_scan()" in source
    assert hasattr(reservation_service, "run_reservation_scan")
    assert hasattr(reservation_service, "auto_close_overdue_reservations")
    assert hasattr(reservation_service, "mark_no_show_reservations")