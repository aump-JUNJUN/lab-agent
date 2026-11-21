"""L2.1 创建接口幂等账本。"""

from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.api import api, reservation as reservation_api
from app.common.exceptions import (
    BusinessException,
    bussiness_excpetion_hadler,
    global_excpetion_hadler,
    http_excpetion_hadler,
    validation_excpetion_hadler,
)
from app.config import settings
from app.database import get_db
from app.models.request_idempotency import RequestIdempotency
from app.models.reservation import Reservation
from app.models.user import User
from app.services import idempotency_service
from app.utils.password import hash_password

KEY = "abc12345"
KEY_OTHER = "def67890"


def _post(db, user, data, key=None):
    kwargs = {}
    if key is not None:
        kwargs["idempotency_key"] = key
    return reservation_api.create_reservation(data, user, db, **kwargs)


def _reservation_count(db) -> int:
    return db.query(Reservation).count()


def _ledger(db):
    return db.query(RequestIdempotency).order_by(RequestIdempotency.id).all()


def _seed_ledger(db, user, data, *, key=KEY, status="processing", response=None, update_time=None, create_time=None):
    row = RequestIdempotency(
        user_id=user.id,
        idempotency_key=key,
        operation=idempotency_service.OP_CREATE,
        request_hash=idempotency_service.build_request_hash(data),
        status=status,
        response=response,
    )
    if create_time is not None:
        row.create_time = create_time
    if update_time is not None:
        row.update_time = update_time
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_i1_create_without_key_returns_identity(db, student, shared_lab, make_request):
    body = _post(db, student, make_request())
    assert body.code == 200
    assert body.data["status"] == 0
    assert body.data["status_text"] == "待审核"
    assert _reservation_count(db) == 1
    assert _ledger(db) == []


def test_i2_same_key_replays_without_second_write(db, student, shared_lab, make_request):
    data = make_request()
    first = _post(db, student, data, KEY)
    shared_lab.status = 0
    db.commit()
    second = _post(db, student, data, KEY)
    assert first.data["id"] == second.data["id"]
    assert second.data["status_text"] == "待审核"
    assert _reservation_count(db) == 1
    assert len(_ledger(db)) == 1
    assert _ledger(db)[0].status == "success"


def test_i3_same_key_different_payload_is_reused(db, student, shared_lab, make_request):
    data = make_request()
    _post(db, student, data, KEY)
    with pytest.raises(BusinessException) as error:
        _post(db, student, make_request(people_count=2), KEY)
    assert error.value.reason_code == "IDEMPOTENCY_KEY_REUSED"
    assert error.value.code == 409
    assert _reservation_count(db) == 1
    assert len(_ledger(db)) == 1


def test_i4_same_key_different_users_are_independent(db, student, shared_lab, make_request):
    other = User(
        username="other-student",
        password="unused",
        name="other",
        role="student",
        status=1,
    )
    db.add(other)
    db.commit()
    db.refresh(other)
    first = _post(db, student, make_request(), KEY)
    second = _post(db, other, make_request(start_time="12:00", end_time="13:00"), KEY)
    assert first.data["id"] != second.data["id"]
    assert _reservation_count(db) == 2
    assert len(_ledger(db)) == 2


def test_i5_failed_attempt_can_retry(db, student, shared_lab, make_request):
    data = make_request()
    shared_lab.status = 0
    db.commit()
    with pytest.raises(BusinessException) as error:
        _post(db, student, data, KEY)
    assert error.value.reason_code == "LAB_CLOSED"
    assert _ledger(db)[0].status == "failed"
    assert _reservation_count(db) == 0

    shared_lab.status = 1
    db.commit()
    body = _post(db, student, data, KEY)
    assert body.data["status"] == 0
    assert _reservation_count(db) == 1
    assert _ledger(db)[0].status == "success"
    assert len(_ledger(db)) == 1


def test_i6_in_progress_does_not_create(db, student, shared_lab, make_request):
    data = make_request()
    _seed_ledger(db, student, data, update_time=datetime.now())
    with pytest.raises(BusinessException) as error:
        _post(db, student, data, KEY)
    assert error.value.reason_code == "IDEMPOTENCY_IN_PROGRESS"
    assert error.value.code == 409
    assert _reservation_count(db) == 0
    assert len(_ledger(db)) == 1
    assert _ledger(db)[0].status == "processing"


def test_i7_stale_processing_is_claimed(db, student, shared_lab, make_request):
    data = make_request()
    row = _seed_ledger(
        db,
        student,
        data,
        update_time=datetime.now() - timedelta(minutes=10),
    )
    body = _post(db, student, data, KEY)
    ledger = _ledger(db)
    assert body.data["id"]
    assert _reservation_count(db) == 1
    assert len(ledger) == 1
    assert ledger[0].id == row.id
    assert ledger[0].status == "success"


def test_i8_invalid_key_rejected(db, student, shared_lab, make_request):
    data = make_request()
    for key in ("abcde", "abc 12345", "预约键-123456"):
        with pytest.raises(BusinessException) as error:
            _post(db, student, data, key)
        assert error.value.reason_code == "IDEMPOTENCY_KEY_INVALID"
        assert error.value.code == 422
    assert _reservation_count(db) == 0
    assert _ledger(db) == []


def test_i9_key_case_is_normalized(db, student, shared_lab, make_request):
    data = make_request()
    first = _post(db, student, data, "ABC12345")
    second = _post(db, student, data, "abc12345")
    assert first.data["id"] == second.data["id"]
    assert _reservation_count(db) == 1
    assert len(_ledger(db)) == 1
    assert _ledger(db)[0].idempotency_key == "abc12345"


def test_i10_item_order_does_not_change_hash(db, student, shared_lab, make_request, make_equipment):
    scope = make_equipment(shared_lab, name="示波器甲")
    laser = make_equipment(shared_lab, name="激光器甲")
    first_items = [
        {"equipment_id": scope.id, "quantity": 1},
        {"equipment_id": laser.id, "quantity": 1},
    ]
    second_items = list(reversed(first_items))
    first = make_request(items=first_items)
    second = make_request(items=second_items)
    assert idempotency_service.build_request_hash(first) == idempotency_service.build_request_hash(second)
    created = _post(db, student, first, KEY)
    replayed = _post(db, student, second, KEY)
    assert created.data["id"] == replayed.data["id"]
    assert _reservation_count(db) == 1
    assert len(_ledger(db)) == 1


def test_i11_course_whitespace_does_not_change_hash(db, student, shared_lab, make_request):
    padded = make_request(course=" 高等数学 ")
    plain = make_request(course="高等数学")
    assert idempotency_service.build_request_hash(padded) == idempotency_service.build_request_hash(plain)
    first = _post(db, student, padded, KEY)
    second = _post(db, student, plain, KEY)
    assert first.data["id"] == second.data["id"]
    assert _reservation_count(db) == 1


def test_i12_success_without_response_is_state_lost(db, student, shared_lab, make_request):
    data = make_request()
    _seed_ledger(db, student, data, status="success", response=None)
    with pytest.raises(BusinessException) as error:
        _post(db, student, data, KEY)
    assert error.value.code == 500
    assert error.value.reason_code == "IDEMPOTENCY_STATE_LOST"
    assert _reservation_count(db) == 0
    assert len(_ledger(db)) == 1


def test_i13_unique_user_key(db, student, make_request):
    data = make_request()
    _seed_ledger(db, student, data)
    with pytest.raises(IntegrityError):
        _seed_ledger(db, student, data)
    db.rollback()
    assert len(_ledger(db)) == 1


def test_i14_cleanup_respects_retention_and_limit(db, student, make_request):
    now = datetime(2026, 6, 2, 12, 0)
    data = make_request()
    for index in range(3):
        _seed_ledger(
            db,
            student,
            data,
            key=f"oldkey{index}x",
            status="success",
            response={"id": index, "status": 0, "status_text": "待审核"},
            create_time=now - timedelta(hours=25),
        )
    _seed_ledger(
        db,
        student,
        data,
        key="recentkey",
        status="success",
        response={"id": 9, "status": 0, "status_text": "待审核"},
        create_time=now - timedelta(hours=1),
    )
    deleted = idempotency_service.cleanup_expired(now=now, limit=2)
    assert deleted == 2
    remaining = {row.idempotency_key for row in _ledger(db)}
    assert "recentkey" in remaining
    assert len(remaining) == 2
    deleted_again = idempotency_service.cleanup_expired(now=now, limit=500)
    assert deleted_again == 1
    assert [row.idempotency_key for row in _ledger(db)] == ["recentkey"]


def _build_app(db_session):
    app = FastAPI()
    app.include_router(api)
    app.add_exception_handler(BusinessException, bussiness_excpetion_hadler)
    app.add_exception_handler(HTTPException, http_excpetion_hadler)
    app.add_exception_handler(RequestValidationError, validation_excpetion_hadler)
    app.add_exception_handler(Exception, global_excpetion_hadler)

    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    return app


def test_i15_testclient_header_replays(db, shared_lab):
    user = User(
        username="idem_student",
        password=hash_password("123456"),
        name="idem",
        role="student",
        status=1,
    )
    db.add(user)
    db.commit()
    client = TestClient(_build_app(db))
    token = client.post(
        "/api/auth/login",
        json={"username": "idem_student", "password": "123456"},
    ).json()["data"]["token"]
    payload = {
        "lab_id": shared_lab.id,
        "date": "2099-01-01",
        "start_time": "10:00",
        "end_time": "11:00",
        "purpose": "personal",
        "people_count": 1,
        "items": [],
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Idempotency-Key": KEY,
    }
    first = client.post("/api/reservation", json=payload, headers=headers)
    second = client.post("/api/reservation", json=payload, headers=headers)
    assert first.status_code == 200
    assert first.json()["data"]["id"] == second.json()["data"]["id"]
    assert first.json()["data"]["status_text"] == "待审核"
    assert _reservation_count(db) == 1
    assert len(_ledger(db)) == 1


def test_i16_switch_off_ignores_key(db, student, shared_lab, make_request, monkeypatch):
    monkeypatch.setattr(settings, "LAB_AGENT_IDEMPOTENCY_ENABLED", False)
    body = _post(db, student, make_request(), KEY)
    assert body.data["status"] == 0
    assert _reservation_count(db) == 1
    assert _ledger(db) == []
