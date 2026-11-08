from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

from app.api.closure import router as closure_router
from app.api.lab_schedule import router as lab_schedule_router
from app.common.exceptions import (
    BusinessException,
    bussiness_excpetion_hadler,
    http_excpetion_hadler,
    validation_excpetion_hadler,
)
from app.database import get_db
from app.utils.jwt import create_access_token


def auth(user):
    token = create_access_token(user.id)
    return {"Authorization": f"Bearer {token}"}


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


def client_for(db):
    app = FastAPI()
    app.include_router(lab_schedule_router, prefix="/api")
    app.include_router(closure_router, prefix="/api")
    app.add_exception_handler(BusinessException, bussiness_excpetion_hadler)
    app.add_exception_handler(RequestValidationError, validation_excpetion_hadler)
    app.add_exception_handler(HTTPException, http_excpetion_hadler)

    def override_db():
        yield db

    app.dependency_overrides[get_db] = override_db
    return TestClient(app)


def test_schedule_requires_login(db, shared_lab):
    response = client_for(db).get(f"/api/lab/{shared_lab.id}/schedule")
    assert response.status_code == 401


def test_schedule_returns_seven_default_rows(db, student, shared_lab):
    response = client_for(db).get(
        f"/api/lab/{shared_lab.id}/schedule", headers=auth(student)
    )
    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 200
    assert [row["weekday"] for row in body["data"]] == [1, 2, 3, 4, 5, 6, 7]
    assert body["data"][6]["is_open"] == 0
    assert body["data"][0]["open_time"] == "08:00"


def test_missing_lab_schedule_is_rejected(db, student):
    response = client_for(db).get("/api/lab/99999/schedule", headers=auth(student))
    assert response.json()["message"] == "实验室不存在"


def test_student_cannot_save_schedule(db, student, shared_lab):
    response = client_for(db).put(
        f"/api/lab/{shared_lab.id}/schedule",
        json=schedules(),
        headers=auth(student),
    )
    assert response.json()["code"] == 403


def test_admin_saves_and_reads_schedule(db, admin, shared_lab):
    client = client_for(db)
    saved = client.put(
        f"/api/lab/{shared_lab.id}/schedule",
        json=schedules(closed=(1, 7)),
        headers=auth(admin),
    )
    assert saved.json()["code"] == 200
    assert saved.json()["data"][0]["is_open"] == 0
    loaded = client.get(f"/api/lab/{shared_lab.id}/schedule", headers=auth(admin))
    assert loaded.json()["data"][0]["open_time"] is None
    assert loaded.json()["data"][1]["open_time"] == "08:00"


def test_incomplete_schedule_is_rejected(db, admin, shared_lab):
    payload = schedules()
    payload["schedules"] = payload["schedules"][:6]
    response = client_for(db).put(
        f"/api/lab/{shared_lab.id}/schedule",
        json=payload,
        headers=auth(admin),
    )
    assert response.status_code == 422


def test_open_status_requires_date(db, student, shared_lab):
    response = client_for(db).get(
        f"/api/lab/{shared_lab.id}/open-status", headers=auth(student)
    )
    assert response.status_code == 422


def test_open_status_uses_weekday_schedule(db, student, shared_lab):
    response = client_for(db).get(
        f"/api/lab/{shared_lab.id}/open-status",
        params={"date": "2099-01-01"},
        headers=auth(student),
    )
    data = response.json()["data"]
    assert data["is_open"] is True
    assert data["open_time"] == "08:00"
    assert data["close_time"] == "17:00"


def test_open_status_reports_closed_lab(db, student, shared_lab):
    shared_lab.status = 0
    db.commit()
    response = client_for(db).get(
        f"/api/lab/{shared_lab.id}/open-status",
        params={"date": "2099-01-01"},
        headers=auth(student),
    )
    data = response.json()["data"]
    assert data["is_open"] is False
    assert data["reason_code"] == "LAB_CLOSED"
    assert data["message"] == "实验室已关闭"


def test_closure_create_list_and_delete(db, admin, student, shared_lab, frozen_now):
    client = client_for(db)
    created = client.post(
        "/api/closure",
        json={"lab_id": shared_lab.id, "date": "2099-01-01", "reason": "  检修  "},
        headers=auth(admin),
    )
    assert created.json()["data"]["cancelled_count"] == 0

    listed = client.get("/api/closure/list", headers=auth(admin))
    assert listed.json()["data"]["total"] == 1
    row = listed.json()["data"]["list"][0]
    assert row["lab_name"] == shared_lab.name
    assert row["creator_name"] == admin.name
    assert row["reason"] == "检修"

    denied = client.get("/api/closure/list", headers=auth(student))
    assert denied.json()["code"] == 403

    status = client.get(
        f"/api/lab/{shared_lab.id}/open-status",
        params={"date": "2099-01-01"},
        headers=auth(student),
    )
    assert status.json()["data"]["reason_code"] == "LAB_CLOSED_TEMP"
    assert status.json()["data"]["closure_reason"] == "检修"

    deleted = client.delete(f"/api/closure/{row['id']}", headers=auth(admin))
    assert deleted.json()["code"] == 200
    again = client.get("/api/closure/list", headers=auth(admin))
    assert again.json()["data"]["total"] == 0
