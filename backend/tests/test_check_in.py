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
from app.services import reservation_service


def _load_reservation_api():
    path = Path(__file__).resolve().parents[1] / "app" / "api" / "reservation.py"
    spec = importlib.util.spec_from_file_location("phase4_reservation", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


reservation_api = _load_reservation_api()


def freeze(monkeypatch, moment):
    monkeypatch.setattr(reservation_service, "current_datetime", lambda: moment)


def add_reservation(
    db,
    user,
    lab,
    *,
    date="2026-11-09",
    start_time="09:00",
    end_time="10:00",
    status=ReservationStatus.APPROVED,
    people_count=1,
):
    item = Reservation(
        user_id=user.id,
        lab_id=lab.id,
        date=date,
        start_time=start_time,
        end_time=end_time,
        purpose="personal",
        people_count=people_count,
        status=status,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def fresh(db, item_id):
    db.expire_all()
    return db.get(Reservation, item_id)


def test_check_in_time_boundaries(db, student, shared_lab, monkeypatch):
    cases = [
        (datetime(2026, 11, 9, 8, 59, 59), False, "未到签到时间"),
        (datetime(2026, 11, 9, 9, 0, 0), True, None),
        (datetime(2026, 11, 9, 9, 14, 59), True, None),
        (datetime(2026, 11, 9, 9, 15, 0), True, None),
        (datetime(2026, 11, 9, 9, 15, 1), False, "已超过签到时间，不能签到"),
    ]
    for moment, ok, message in cases:
        item = add_reservation(db, student, shared_lab)
        freeze(monkeypatch, moment)
        if ok:
            reservation_service.check_in_reservation(db, student, item.id)
            saved = fresh(db, item.id)
            assert saved.status == ReservationStatus.IN_USE
            assert saved.check_in_time == moment
        else:
            with pytest.raises(BusinessException) as error:
                reservation_service.check_in_reservation(db, student, item.id)
            assert error.value.message == message
            assert fresh(db, item.id).status == ReservationStatus.APPROVED


def test_short_reservation_deadline_is_end_time(db, student, shared_lab, monkeypatch):
    item = add_reservation(db, student, shared_lab, end_time="09:10")
    freeze(monkeypatch, datetime(2026, 11, 9, 9, 10, 0))
    reservation_service.check_in_reservation(db, student, item.id)
    assert fresh(db, item.id).status == ReservationStatus.IN_USE

    late = add_reservation(db, student, shared_lab, end_time="09:10")
    freeze(monkeypatch, datetime(2026, 11, 9, 9, 10, 1))
    with pytest.raises(BusinessException) as error:
        reservation_service.check_in_reservation(db, student, late.id)
    assert error.value.message == "已超过签到时间，不能签到"


def test_check_in_rejects_other_user_missing_and_bad_dates(db, student, shared_lab, monkeypatch):
    other = User(
        username="other",
        password="unused",
        name="other",
        role="student",
        status=1,
    )
    db.add(other)
    db.commit()
    item = add_reservation(db, student, shared_lab)
    freeze(monkeypatch, datetime(2026, 11, 9, 9, 0, 0))

    with pytest.raises(BusinessException) as denied:
        reservation_service.check_in_reservation(db, other, item.id)
    assert denied.value.message == "无权限"
    assert denied.value.code == 403

    with pytest.raises(BusinessException) as missing:
        reservation_service.check_in_reservation(db, student, 99999)
    assert missing.value.message == "预约记录不存在"

    future = add_reservation(db, student, shared_lab, date="2026-11-10")
    with pytest.raises(BusinessException) as future_error:
        reservation_service.check_in_reservation(db, student, future.id)
    assert future_error.value.message == "未到签到日期"

    past = add_reservation(db, student, shared_lab, date="2026-11-08")
    with pytest.raises(BusinessException) as past_error:
        reservation_service.check_in_reservation(db, student, past.id)
    assert past_error.value.message == "已超过签到日期"


@pytest.mark.parametrize("status", [0, 2, 3, 4, 5, 6, 7])
def test_check_in_rejects_status_other_than_approved(
    db, student, shared_lab, monkeypatch, status
):
    item = add_reservation(db, student, shared_lab, status=status)
    freeze(monkeypatch, datetime(2026, 11, 9, 9, 0, 0))
    with pytest.raises(BusinessException) as error:
        reservation_service.check_in_reservation(db, student, item.id)
    assert error.value.message == "当前状态无法签到"


def test_repeat_check_in_keeps_the_first_time(db, student, shared_lab, monkeypatch):
    item = add_reservation(db, student, shared_lab)
    first = datetime(2026, 11, 9, 9, 0, 0)
    freeze(monkeypatch, first)
    reservation_service.check_in_reservation(db, student, item.id)
    freeze(monkeypatch, datetime(2026, 11, 9, 9, 5, 0))
    with pytest.raises(BusinessException) as error:
        reservation_service.check_in_reservation(db, student, item.id)
    assert error.value.message == "当前状态无法签到"
    saved = fresh(db, item.id)
    assert saved.status == ReservationStatus.IN_USE
    assert saved.check_in_time == first


def test_conditional_update_loses_when_status_changes_first(
    db, student, shared_lab, monkeypatch
):
    """模拟「条件 UPDATE 前状态已被改掉」的竞争分支；不是真实 MySQL/InnoDB 行锁。"""
    item = add_reservation(db, student, shared_lab)
    freeze(monkeypatch, datetime(2026, 11, 9, 9, 0, 0))
    real_execute = db.execute
    flipped = {"done": False}

    def execute(statement, *args, **kwargs):
        if not flipped["done"] and "check_in_time" in str(statement):
            flipped["done"] = True
            real_execute(
                update(Reservation)
                .where(Reservation.id == item.id)
                .values(status=ReservationStatus.NO_SHOW)
            )
        return real_execute(statement, *args, **kwargs)

    monkeypatch.setattr(db, "execute", execute)
    with pytest.raises(BusinessException) as error:
        reservation_service.check_in_reservation(db, student, item.id)
    assert error.value.message == "当前状态无法签到"
    assert flipped["done"] is True
    saved = fresh(db, item.id)
    assert saved.check_in_time is None
    assert saved.status == ReservationStatus.NO_SHOW


def test_check_in_route_success_forbidden_and_shape(db, student, admin, shared_lab, monkeypatch):
    item = add_reservation(db, student, shared_lab)
    freeze(monkeypatch, datetime(2026, 11, 9, 9, 0, 0))
    body = reservation_api.check_in_reservation(item.id, student, db)
    assert body.code == 200
    assert body.message == "请求成功"
    assert body.data is None
    assert fresh(db, item.id).status == ReservationStatus.IN_USE

    other = add_reservation(db, student, shared_lab)
    with pytest.raises(BusinessException) as denied:
        reservation_api.check_in_reservation(other.id, admin, db)
    assert denied.value.code == 403
    assert denied.value.message == "无权限"

    with pytest.raises(HTTPException) as unauthorized:
        get_current_user("not-a-token", db)
    assert unauthorized.value.status_code == 401

    signature = inspect.signature(reservation_api.check_in_reservation)
    assert signature.parameters["reservation_id"].annotation is int
    assert signature.parameters["current_user"].default.dependency is get_current_user

    put_paths = []
    get_paths = []
    for route in reservation_api.router.routes:
        methods = getattr(route, "methods", set())
        path = getattr(route, "path", "")
        if "PUT" in methods:
            put_paths.append(path)
        if "GET" in methods:
            get_paths.append(path)
    assert "/reservation/list" in get_paths
    assert "/reservation/availability" in get_paths
    assert "/reservation/{reservation_id}/check-in" in put_paths
    assert put_paths.index("/reservation/{reservation_id}/cancel") < put_paths.index(
        "/reservation/{reservation_id}/check-in"
    )


def test_in_use_still_occupies_seats(db, student, admin, shared_lab, make_request, frozen_now):
    add_reservation(
        db,
        student,
        shared_lab,
        date="2099-01-01",
        start_time="10:00",
        end_time="11:00",
        status=ReservationStatus.IN_USE,
        people_count=20,
    )
    with pytest.raises(BusinessException) as error:
        reservation_service.create_reservation(db, admin, make_request(people_count=1))
    assert error.value.message == "该时段实验室剩余座位不足，还剩 0 个座位"
