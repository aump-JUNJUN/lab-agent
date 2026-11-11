"""一条完整 HTTP 冒烟：登录 → 可约 → 创建 → 审核 → 签到 → 签退。

用 TestClient 走真实路由注册、鉴权、序列化与异常处理器，不替代 service 单测。
"""

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

from app.api import api
from app.common.enums import ReservationStatus
from app.common.exceptions import (
    BusinessException,
    bussiness_excpetion_hadler,
    global_excpetion_hadler,
    http_excpetion_hadler,
    validation_excpetion_hadler,
)
from app.database import get_db
from app.models.user import User
from app.utils.password import hash_password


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


def _auth_header(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_reservation_happy_path_smoke(db, shared_lab, frozen_now):
    # 与 frozen_now 对齐：2026-06-01 12:00，预约当天 12:00-13:00
    password = "123456"
    student = User(
        username="smoke_student",
        password=hash_password(password),
        name="smoke_student",
        role="student",
        status=1,
    )
    admin = User(
        username="smoke_admin",
        password=hash_password(password),
        name="smoke_admin",
        role="admin",
        status=1,
    )
    db.add_all([student, admin])
    db.commit()
    db.refresh(student)
    db.refresh(admin)

    client = TestClient(_build_app(db))

    student_login = client.post(
        "/api/auth/login",
        json={"username": "smoke_student", "password": password},
    )
    assert student_login.status_code == 200
    student_body = student_login.json()
    assert student_body["code"] == 200
    student_token = student_body["data"]["token"]
    assert student_token
    assert "password" not in student_body["data"]["user"]

    admin_login = client.post(
        "/api/auth/login",
        json={"username": "smoke_admin", "password": password},
    )
    assert admin_login.status_code == 200
    admin_token = admin_login.json()["data"]["token"]

    availability = client.get(
        "/api/reservation/availability",
        params={
            "date": "2026-06-01",
            "start_time": "12:00",
            "end_time": "13:00",
            "people_count": 1,
            "lab_id": shared_lab.id,
        },
        headers=_auth_header(student_token),
    )
    assert availability.status_code == 200
    assert availability.json()["code"] == 200
    assert availability.json()["data"]["total"] >= 1

    created = client.post(
        "/api/reservation",
        json={
            "lab_id": shared_lab.id,
            "date": "2026-06-01",
            "start_time": "12:00",
            "end_time": "13:00",
            "purpose": "personal",
            "people_count": 1,
            "items": [],
        },
        headers=_auth_header(student_token),
    )
    assert created.status_code == 200
    assert created.json()["code"] == 200

    listed = client.get(
        "/api/reservation/list",
        params={"page": 1, "page_size": 10},
        headers=_auth_header(student_token),
    )
    assert listed.status_code == 200
    rows = listed.json()["data"]["list"]
    assert len(rows) == 1
    reservation_id = rows[0]["id"]
    assert rows[0]["status"] == ReservationStatus.PENDING

    audited = client.put(
        f"/api/reservation/{reservation_id}/audit",
        json={"status": ReservationStatus.APPROVED},
        headers=_auth_header(admin_token),
    )
    assert audited.status_code == 200
    assert audited.json()["code"] == 200

    checked_in = client.put(
        f"/api/reservation/{reservation_id}/check-in",
        headers=_auth_header(student_token),
    )
    assert checked_in.status_code == 200
    assert checked_in.json()["code"] == 200

    checked_out = client.put(
        f"/api/reservation/{reservation_id}/check-out",
        json={"usage_note": "smoke ok"},
        headers=_auth_header(student_token),
    )
    assert checked_out.status_code == 200
    assert checked_out.json()["code"] == 200

    final = client.get(
        "/api/reservation/list",
        params={"page": 1, "page_size": 10},
        headers=_auth_header(student_token),
    )
    assert final.json()["data"]["list"][0]["status"] == ReservationStatus.COMPLETED
    assert final.json()["data"]["list"][0]["usage_note"] == "smoke ok"
