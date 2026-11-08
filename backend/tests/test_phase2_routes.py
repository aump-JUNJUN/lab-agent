import importlib.util
import inspect
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.common.exceptions import BusinessException
from app.dependencies.auth import get_current_admin
from app.schemas.lab_schedule import LabScheduleSaveRequest


def _load_module(filename):
    # 直接加载路由文件，避免执行 app.api 包初始化时去读测试桩里没有的配置。
    path = Path(__file__).resolve().parents[1] / "app" / "api" / filename
    spec = importlib.util.spec_from_file_location(f"phase2_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


schedule_api = _load_module("lab_schedule.py")
closure_api = _load_module("closure.py")


def schedules(closed=()):
    return {
        "schedules": [
            {
                "weekday": day,
                "is_open": 0 if day in closed else 1,
                "open_time": None if day in closed else "08:00",
                "close_time": None if day in closed else "17:00",
            }
            for day in range(1, 8)
        ]
    }


def test_schedule_returns_seven_default_rows(db, student, shared_lab):
    body = schedule_api.get_lab_schedule(shared_lab.id, student, db)
    assert body.code == 200
    assert [row.weekday for row in body.data] == [1, 2, 3, 4, 5, 6, 7]
    assert body.data[6].is_open == 0
    assert body.data[0].open_time == "08:00"


def test_missing_lab_schedule_is_rejected(db, student):
    with pytest.raises(BusinessException) as error:
        schedule_api.get_lab_schedule(99999, student, db)
    assert error.value.message == "实验室不存在"


def test_student_cannot_manage_schedule(student):
    with pytest.raises(BusinessException) as error:
        get_current_admin(student)
    assert error.value.code == 403


def test_admin_saves_and_reads_schedule(db, admin, shared_lab):
    saved = schedule_api.save_lab_schedule(
        shared_lab.id, LabScheduleSaveRequest(**schedules(closed=(1, 7))), admin, db
    )
    assert saved.code == 200
    assert saved.data[0].is_open == 0
    loaded = schedule_api.get_lab_schedule(shared_lab.id, admin, db)
    assert loaded.data[0].open_time is None
    assert loaded.data[1].open_time == "08:00"


def test_incomplete_schedule_is_rejected():
    payload = schedules()
    payload["schedules"] = payload["schedules"][:6]
    with pytest.raises(ValidationError):
        LabScheduleSaveRequest(**payload)


def test_open_status_date_is_required():
    date = inspect.signature(schedule_api.get_lab_open_status).parameters["date"]
    assert date.default is inspect.Parameter.empty


def test_open_status_uses_weekday_schedule(db, student, shared_lab):
    body = schedule_api.get_lab_open_status(shared_lab.id, "2099-01-01", student, db)
    assert body.data.is_open is True
    assert body.data.open_time == "08:00"
    assert body.data.close_time == "17:00"


def test_open_status_reports_closed_lab(db, student, shared_lab):
    shared_lab.status = 0
    db.commit()
    body = schedule_api.get_lab_open_status(shared_lab.id, "2099-01-01", student, db)
    assert body.data.is_open is False
    assert body.data.reason_code == "LAB_CLOSED"
    assert body.data.message == "实验室已关闭"


def test_closure_create_list_and_delete(db, admin, student, shared_lab, frozen_now):
    from app.schemas.lab_closure import LabClosureCreateRequest

    created = closure_api.create_closure(
        LabClosureCreateRequest(lab_id=shared_lab.id, date="2099-01-01", reason="  检修  "),
        admin,
        db,
    )
    assert created.data["cancelled_count"] == 0

    listed = closure_api.get_closure_list(1, 10, None, None, None, admin, db)
    assert listed.data.total == 1
    row = listed.data.list[0]
    assert row.lab_name == shared_lab.name
    assert row.creator_name == admin.name
    assert row.reason == "检修"

    with pytest.raises(BusinessException) as error:
        get_current_admin(student)
    assert error.value.code == 403

    status = schedule_api.get_lab_open_status(shared_lab.id, "2099-01-01", student, db)
    assert status.data.reason_code == "LAB_CLOSED_TEMP"
    assert status.data.closure_reason == "检修"

    deleted = closure_api.delete_closure(row.id, admin, db)
    assert deleted.code == 200
    again = closure_api.get_closure_list(1, 10, None, None, None, admin, db)
    assert again.data.total == 0
