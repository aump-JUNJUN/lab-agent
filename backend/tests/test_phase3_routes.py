import asyncio
import importlib.util
import inspect
import json
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.common.exceptions import BusinessException, bussiness_excpetion_hadler
from app.dependencies.auth import get_current_admin, get_current_user
from app.schemas.equipment import EquipmentCreateRequest, EquipmentUpdateRequest
from app.schemas.reservation import ReservationCreateRequest
from app.schemas.training import TrainingCreateRequest, TrainingUpdateRequest


def _load_module(filename):
    path = Path(__file__).resolve().parents[1] / "app" / "api" / filename
    spec = importlib.util.spec_from_file_location(f"phase3_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


reservation_api = _load_module("reservation.py")
training_api = _load_module("training.py")
equipment_api = _load_module("equipment.py")


def render(exc: BusinessException):
    response = asyncio.run(bussiness_excpetion_hadler(None, exc))
    return json.loads(response.body)


def route_keys(router):
    keys = []
    for route in router.routes:
        methods = getattr(route, "methods", None)
        path = getattr(route, "path", None)
        if not methods or path is None:
            continue
        for method in methods:
            keys.append((method, path))
    return keys


def test_availability_returns_labs(db, student, shared_lab):
    body = reservation_api.get_reservation_availability(
        "2099-01-01",
        "10:00",
        "11:00",
        1,
        shared_lab.id,
        None,
        None,
        1,
        20,
        student,
        db,
    )
    assert body.code == 200
    assert body.data.total == 1
    assert body.data.list[0].lab_id == shared_lab.id
    assert body.data.list[0].available is True


def test_availability_required_query_has_no_default():
    signature = inspect.signature(reservation_api.get_reservation_availability)
    for name in ("date", "start_time", "end_time"):
        assert signature.parameters[name].default is inspect.Parameter.empty


def test_availability_rejects_missing_lab_and_zero_people(db, student):
    with pytest.raises(BusinessException) as missing:
        reservation_api.get_reservation_availability(
            "2099-01-01", "10:00", "11:00", 1, 99999, None, None, 1, 20, student, db
        )
    assert missing.value.message == "实验室不存在"
    assert render(missing.value)["data"] is None

    with pytest.raises(BusinessException) as people:
        reservation_api.get_reservation_availability(
            "2099-01-01", "10:00", "11:00", 0, None, None, None, 1, 20, student, db
        )
    assert people.value.message == "人数必须大于 0"


def test_training_routes_cover_own_list_and_admin_crud(
    db, admin, student, shared_lab, make_equipment
):
    laser = make_equipment(shared_lab, name="氦氖激光器")
    other_item = make_equipment(shared_lab, name="离心机")
    created = training_api.create_training(
        TrainingCreateRequest(
            user_id=student.id,
            equipment_id=laser.id,
            passed_at="2026-01-01",
            expires_at="2026-12-31",
            remark="激光安全培训",
        ),
        admin,
        db,
    )
    assert created.code == 200
    assert created.data.created_by == admin.id
    assert created.data.user_name == student.name

    training_api.create_training(
        TrainingCreateRequest(
            user_id=admin.id,
            equipment_id=other_item.id,
            passed_at="2026-01-01",
            expires_at="2026-06-01",
        ),
        admin,
        db,
    )

    mine = training_api.get_my_training(1, 10, student, db)
    assert mine.data.total == 1
    assert mine.data.list[0].equipment_id == laser.id

    listed = training_api.get_training_list(1, 10, student.id, laser.id, None, admin, db)
    assert listed.data.total == 1
    assert listed.data.list[0].equipment_name == "氦氖激光器"

    with pytest.raises(BusinessException) as status_error:
        training_api.get_training_list(1, 10, None, None, "missing", admin, db)
    assert status_error.value.message == "培训状态只能是 valid 或 expired"

    with pytest.raises(BusinessException) as crossed:
        training_api.update_training(
            created.data.id,
            TrainingUpdateRequest(passed_at="2027-01-01"),
            admin,
            db,
        )
    assert crossed.value.message == "通过日期不能晚于失效日期"

    updated = training_api.update_training(
        created.data.id,
        TrainingUpdateRequest(expires_at="2027-12-31", remark="续期"),
        admin,
        db,
    )
    assert updated.data.expires_at == "2027-12-31"
    assert updated.data.remark == "续期"

    deleted = training_api.delete_training(created.data.id, admin, db)
    assert deleted.code == 200
    assert deleted.data is None
    with pytest.raises(BusinessException) as missing:
        training_api.delete_training(created.data.id, admin, db)
    assert missing.value.message == "培训记录不存在"


def test_student_cannot_manage_training_and_bad_token_is_rejected(db, student):
    with pytest.raises(BusinessException) as error:
        get_current_admin(student)
    assert error.value.code == 403

    with pytest.raises(HTTPException) as unauthorized:
        get_current_user("not-a-token", db)
    assert unauthorized.value.status_code == 401


def test_equipment_routes_read_and_write_require_training(db, admin, student, shared_lab):
    created = equipment_api.create_equipment(
        EquipmentCreateRequest(
            lab_id=shared_lab.id,
            name="须培训设备",
            quantity=1,
            require_training=True,
        ),
        admin,
        db,
    )
    assert created.data.require_training is True

    listed = equipment_api.get_equipment_list(1, 10, None, shared_lab.id, student, db)
    assert listed.data.list[0].require_training is True

    detail = equipment_api.get_equipment(created.data.id, student, db)
    assert detail.data.require_training is True
    assert detail.data.lab_name == shared_lab.name

    updated = equipment_api.update_equipment(
        created.data.id,
        EquipmentUpdateRequest(require_training=False),
        admin,
        db,
    )
    assert updated.data.require_training is False

    paths = [route.path for route in equipment_api.router.routes if hasattr(route, "path")]
    assert paths.index("/equipment/list") < paths.index("/equipment/{equipment_id}")


def test_delete_equipment_keeps_training_when_reservation_exists(
    db, admin, student, shared_lab, make_equipment
):
    plain = make_equipment(shared_lab, name="只挂培训")
    training_api.create_training(
        TrainingCreateRequest(
            user_id=student.id,
            equipment_id=plain.id,
            passed_at="2026-01-01",
            expires_at="2026-12-31",
        ),
        admin,
        db,
    )
    removed = equipment_api.delete_equipment(plain.id, admin, db)
    assert removed.code == 200

    used = make_equipment(shared_lab, name="已被预约")
    training_api.create_training(
        TrainingCreateRequest(
            user_id=student.id,
            equipment_id=used.id,
            passed_at="2026-01-01",
            expires_at="2026-12-31",
        ),
        admin,
        db,
    )
    reservation_api.create_reservation(
        ReservationCreateRequest(
            lab_id=shared_lab.id,
            date="2099-01-01",
            start_time="10:00",
            end_time="11:00",
            purpose="personal",
            people_count=1,
            items=[{"equipment_id": used.id, "quantity": 1}],
        ),
        student,
        db,
    )
    db.execute(text("PRAGMA foreign_keys=ON"))
    with pytest.raises(BusinessException) as error:
        equipment_api.delete_equipment(used.id, admin, db)
    assert error.value.message == "设备已被预约引用，无法删除"


def test_create_reservation_training_error_is_structured(
    db, student, shared_lab, make_equipment
):
    laser = make_equipment(shared_lab, name="氦氖激光器")
    laser.require_training = 1
    db.commit()
    with pytest.raises(BusinessException) as error:
        reservation_api.create_reservation(
            ReservationCreateRequest(
                lab_id=shared_lab.id,
                date="2099-01-01",
                start_time="10:00",
                end_time="11:00",
                purpose="personal",
                people_count=1,
                items=[{"equipment_id": laser.id, "quantity": 1}],
            ),
            student,
            db,
        )
    body = render(error.value)
    assert body["code"] == 500
    assert body["data"]["reason_code"] == "TRAINING_MISSING"
    assert isinstance(body["data"]["details"], dict)
    assert body["data"]["details"]["equipment_id"] == laser.id


def test_registered_routes_are_unique():
    training_paths = {path for _, path in route_keys(training_api.router)}
    assert "/training/my" in training_paths
    assert "/training/list" in training_paths
    assert "/training" in training_paths
    assert "/training/{training_id}" in training_paths

    reservation_paths = {path for _, path in route_keys(reservation_api.router)}
    assert "/reservation/availability" in reservation_paths

    keys = route_keys(training_api.router) + route_keys(reservation_api.router)
    keys += route_keys(equipment_api.router)
    assert len(keys) == len(set(keys))

    init_file = Path(__file__).resolve().parents[1] / "app" / "api" / "__init__.py"
    source = init_file.read_text(encoding="utf-8")
    assert "include_router(training_router)" in source
