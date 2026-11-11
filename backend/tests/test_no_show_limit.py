import importlib.util
import inspect
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import update

from app.common.enums import ReservationStatus
from app.common.exceptions import BusinessException
from app.dependencies.auth import get_current_admin
from app.models.reservation import Reservation
from app.schemas.reservation import VoidNoShowRequest
from app.services import availability_service, no_show_service, reservation_service


def _load_reservation_api():
    path = Path(__file__).resolve().parents[1] / "app" / "api" / "reservation.py"
    spec = importlib.util.spec_from_file_location("phase4_no_show_reservation", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


reservation_api = _load_reservation_api()


def add_no_show(
    db,
    user,
    lab,
    *,
    date="2026-05-01",
    no_show_voided=0,
    void_reason=None,
    voided_by=None,
    voided_at=None,
    status=ReservationStatus.NO_SHOW,
):
    item = Reservation(
        user_id=user.id,
        lab_id=lab.id,
        date=date,
        start_time="09:00",
        end_time="10:00",
        purpose="personal",
        people_count=1,
        status=status,
        no_show_voided=no_show_voided,
        void_reason=void_reason,
        voided_by=voided_by,
        voided_at=voided_at,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def fresh(db, item_id):
    db.expire_all()
    return db.get(Reservation, item_id)


def test_no_show_count_empty(db, student, frozen_now):
    assert no_show_service.get_no_show_count(db, student.id) == 0


def test_no_show_count_window_and_filters(db, student, shared_lab, frozen_now):
    add_no_show(db, student, shared_lab, date="2026-03-03")
    add_no_show(db, student, shared_lab, date="2026-03-02")
    add_no_show(db, student, shared_lab, date="2026-05-01", no_show_voided=1)
    assert no_show_service.get_no_show_count(db, student.id) == 1


def test_no_show_count_ignores_non_no_show_and_other_user(
    db, student, admin, shared_lab, frozen_now
):
    add_no_show(
        db, student, shared_lab, date="2026-05-01", status=ReservationStatus.COMPLETED
    )
    add_no_show(db, admin, shared_lab, date="2026-05-01")
    assert no_show_service.get_no_show_count(db, student.id) == 0


def test_no_show_count_multiple(db, student, shared_lab, frozen_now):
    add_no_show(db, student, shared_lab, date="2026-05-01")
    add_no_show(db, student, shared_lab, date="2026-05-02")
    assert no_show_service.get_no_show_count(db, student.id) == 2


def test_create_blocked_at_two_no_shows(
    db, student, shared_lab, make_request, frozen_now
):
    add_no_show(db, student, shared_lab, date="2026-05-01")
    add_no_show(db, student, shared_lab, date="2026-05-02")

    with pytest.raises(BusinessException) as error:
        reservation_service.create_reservation(db, student, make_request())

    assert error.value.reason_code == "NO_SHOW_LIMIT"
    assert error.value.details == {"no_show_count": 2, "limit": 2}


def test_create_allowed_with_one_no_show(
    db, student, shared_lab, make_request, frozen_now
):
    add_no_show(db, student, shared_lab, date="2026-05-01")
    reservation_service.create_reservation(db, student, make_request())


def test_create_allowed_after_void(
    db, student, admin, shared_lab, make_request, frozen_now
):
    first = add_no_show(db, student, shared_lab, date="2026-05-01")
    add_no_show(db, student, shared_lab, date="2026-05-02")
    no_show_service.void_no_show(db, admin, first.id, "误判")
    reservation_service.create_reservation(db, student, make_request())


def test_create_ignores_outside_window(
    db, student, shared_lab, make_request, frozen_now
):
    add_no_show(db, student, shared_lab, date="2026-03-02")
    add_no_show(db, student, shared_lab, date="2026-03-01")
    reservation_service.create_reservation(db, student, make_request())


def test_create_date_error_before_no_show_limit(
    db, student, shared_lab, make_request, frozen_now
):
    add_no_show(db, student, shared_lab, date="2026-05-01")
    add_no_show(db, student, shared_lab, date="2026-05-02")
    with pytest.raises(BusinessException) as error:
        reservation_service.create_reservation(
            db, student, make_request(date="2020-01-01")
        )
    assert error.value.message == "预约日期不能小于当前的日期"
    assert error.value.reason_code is None


def test_availability_blocks_all_labs_at_limit(
    db, student, shared_lab, exclusive_lab, frozen_now
):
    add_no_show(db, student, shared_lab, date="2026-05-01")
    add_no_show(db, student, shared_lab, date="2026-05-02")

    result = availability_service.get_availability(
        db,
        student,
        date="2099-01-01",
        start_time="10:00",
        end_time="11:00",
        people_count=1,
    )

    assert result.total == 2
    for lab in result.list:
        assert lab.available is False
        assert lab.remaining_seats == 0
        assert lab.equipments == []
        assert [reason.reason_code for reason in lab.reasons] == ["NO_SHOW_LIMIT"]
        assert lab.reasons[0].details == {"no_show_count": 2, "limit": 2}


def test_availability_normal_with_one_no_show(
    db, student, shared_lab, exclusive_lab, frozen_now
):
    add_no_show(db, student, shared_lab, date="2026-05-01")
    result = availability_service.get_availability(
        db,
        student,
        date="2099-01-01",
        start_time="10:00",
        end_time="11:00",
        people_count=1,
    )
    assert result.total == 2
    assert any(lab.available for lab in result.list)


def test_availability_missing_lab_still_raises(
    db, student, shared_lab, frozen_now
):
    add_no_show(db, student, shared_lab, date="2026-05-01")
    add_no_show(db, student, shared_lab, date="2026-05-02")
    with pytest.raises(BusinessException) as error:
        availability_service.get_availability(
            db,
            student,
            date="2099-01-01",
            start_time="10:00",
            end_time="11:00",
            people_count=1,
            lab_id=99999,
        )
    assert error.value.message == "实验室不存在"


def test_availability_empty_when_keyword_filters_all(
    db, student, shared_lab, frozen_now
):
    add_no_show(db, student, shared_lab, date="2026-05-01")
    add_no_show(db, student, shared_lab, date="2026-05-02")
    result = availability_service.get_availability(
        db,
        student,
        date="2099-01-01",
        start_time="10:00",
        end_time="11:00",
        people_count=1,
        lab_keywords="不存在的实验室关键字",
    )
    assert result.total == 0
    assert result.list == []


def test_void_no_show_success_and_limits(
    db, student, admin, shared_lab, frozen_now
):
    item = add_no_show(db, student, shared_lab)

    no_show_service.void_no_show(db, admin, item.id, "  误判，补核销  ")
    saved = fresh(db, item.id)

    assert saved.status == ReservationStatus.NO_SHOW
    assert saved.no_show_voided == 1
    assert saved.void_reason == "误判，补核销"
    assert saved.voided_by == admin.id
    assert saved.voided_at == frozen_now


def test_void_reason_validation(db, student, admin, shared_lab, frozen_now):
    item = add_no_show(db, student, shared_lab)
    with pytest.raises(BusinessException) as empty:
        no_show_service.void_no_show(db, admin, item.id, "")
    assert empty.value.message == "核销必须填写原因"

    with pytest.raises(BusinessException) as spaces:
        no_show_service.void_no_show(db, admin, item.id, "   ")
    assert spaces.value.message == "核销必须填写原因"

    with pytest.raises(BusinessException) as too_long:
        no_show_service.void_no_show(db, admin, item.id, "x" * 256)
    assert too_long.value.message == "核销原因不能超过 255 个字"

    no_show_service.void_no_show(db, admin, item.id, "x" * 255)
    assert fresh(db, item.id).no_show_voided == 1


def test_void_rejects_invalid_states(db, student, admin, shared_lab, frozen_now):
    with pytest.raises(BusinessException) as missing:
        no_show_service.void_no_show(db, admin, 99999, "误判")
    assert missing.value.message == "预约记录不存在"

    completed = add_no_show(
        db, student, shared_lab, status=ReservationStatus.COMPLETED
    )
    with pytest.raises(BusinessException) as not_no_show:
        no_show_service.void_no_show(db, admin, completed.id, "误判")
    assert not_no_show.value.message == "只有爽约记录可以核销"

    voided = add_no_show(db, student, shared_lab, no_show_voided=1, void_reason="旧")
    with pytest.raises(BusinessException) as already:
        no_show_service.void_no_show(db, admin, voided.id, "再核销")
    assert already.value.message == "该爽约记录已核销"


def test_void_student_forbidden(db, student, shared_lab, frozen_now):
    item = add_no_show(db, student, shared_lab)
    with pytest.raises(BusinessException) as error:
        no_show_service.void_no_show(db, student, item.id, "误判")
    assert error.value.code == 403
    assert error.value.message == "无权限"


def test_void_second_time_keeps_original(
    db, student, admin, shared_lab, frozen_now
):
    item = add_no_show(db, student, shared_lab)
    no_show_service.void_no_show(db, admin, item.id, "第一次")
    with pytest.raises(BusinessException):
        no_show_service.void_no_show(db, admin, item.id, "第二次")
    saved = fresh(db, item.id)
    assert saved.void_reason == "第一次"


def test_void_loses_when_other_admin_wins(
    db, student, admin, shared_lab, frozen_now, monkeypatch
):
    """模拟两位管理员核销时条件 UPDATE 只成功一次；不是真实 MySQL/InnoDB 行锁。"""
    item = add_no_show(db, student, shared_lab)
    real_execute = db.execute
    flipped = {"done": False}

    def execute(statement, *args, **kwargs):
        if not flipped["done"] and getattr(statement, "is_update", False):
            flipped["done"] = True
            real_execute(
                update(Reservation)
                .where(Reservation.id == item.id)
                .values(
                    no_show_voided=1,
                    void_reason="另一个管理员先核销",
                    voided_by=admin.id,
                    voided_at=frozen_now,
                )
            )
            db.commit()
        return real_execute(statement, *args, **kwargs)

    monkeypatch.setattr(db, "execute", execute)

    with pytest.raises(BusinessException) as error:
        no_show_service.void_no_show(db, admin, item.id, "我的原因")

    assert error.value.message == "该爽约记录已核销"
    assert fresh(db, item.id).void_reason == "另一个管理员先核销"


def test_list_filters_voided_and_names(
    db, student, admin, shared_lab, frozen_now
):
    open_item = add_no_show(db, student, shared_lab, date="2026-05-01")
    voided = add_no_show(db, student, shared_lab, date="2026-05-02")
    no_show_service.void_no_show(db, admin, voided.id, "误判")

    open_page = reservation_service.get_reservation_page_list(
        db, admin, 1, 10, status=7, no_show_voided=0
    )
    assert [row.id for row in open_page.list] == [open_item.id]

    voided_page = reservation_service.get_reservation_page_list(
        db, admin, 1, 10, no_show_voided=1
    )
    assert [row.id for row in voided_page.list] == [voided.id]
    assert voided_page.list[0].voided_by_name == admin.name
    assert voided_page.list[0].void_reason == "误判"

    student_page = reservation_service.get_reservation_page_list(
        db, student, 1, 10, status=7
    )
    assert {row.id for row in student_page.list} == {open_item.id, voided.id}


def test_list_voided_filter_forces_no_show_status(
    db, student, admin, shared_lab, frozen_now
):
    add_no_show(db, student, shared_lab, date="2026-05-01")
    page = reservation_service.get_reservation_page_list(
        db, admin, 1, 10, status=1, no_show_voided=0
    )
    assert page.total == 0


def test_void_route_shape_and_admin_dependency(
    db, student, admin, shared_lab, frozen_now
):
    item = add_no_show(db, student, shared_lab)

    body = reservation_api.void_no_show(
        item.id,
        VoidNoShowRequest(reason="误判"),
        admin,
        db,
    )
    assert body.code == 200
    assert body.message == "核销成功"
    assert fresh(db, item.id).no_show_voided == 1

    signature = inspect.signature(reservation_api.void_no_show)
    assert signature.parameters["current_user"].default.dependency is get_current_admin

    put_paths = [
        route.path
        for route in reservation_api.router.routes
        if "PUT" in getattr(route, "methods", set())
    ]
    assert "/reservation/{reservation_id}/void-no-show" in put_paths

    list_signature = inspect.signature(reservation_api.get_reservation_page_list)
    assert "no_show_voided" in list_signature.parameters

    with pytest.raises(BusinessException) as error:
        get_current_admin(student)
    assert error.value.code == 403
