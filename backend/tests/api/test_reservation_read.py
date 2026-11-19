"""我的预约概览、本人分页和爽约状态。"""

from __future__ import annotations

from datetime import timedelta

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient

from app.api import api
from app.common.exceptions import (
    BusinessException,
    bussiness_excpetion_hadler,
    global_excpetion_hadler,
    http_excpetion_hadler,
    validation_excpetion_hadler,
)
from app.database import get_db
from app.models.lab import Lab
from app.models.reservation import Reservation
from app.models.user import User
from app.services.no_show_service import _window_start
from app.utils.datetime_utils import parse_date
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


def _user(db, username: str, role: str) -> User:
    user = User(
        username=username,
        password=hash_password("123456"),
        name=username,
        role=role,
        status=1,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _lab(db) -> Lab:
    lab = Lab(name="概览实验室", capacity=20, status=1, type="shared")
    db.add(lab)
    db.commit()
    db.refresh(lab)
    return lab


def _reservation(db, user, lab, date: str, status: int, start: str = "10:00", **extra):
    item = Reservation(
        user_id=user.id,
        lab_id=lab.id,
        date=date,
        start_time=start,
        end_time="11:00",
        purpose="personal",
        people_count=1,
        status=status,
        **extra,
    )
    db.add(item)
    db.commit()
    return item


def _login(client: TestClient, username: str) -> str:
    res = client.post(
        "/api/auth/login",
        json={"username": username, "password": "123456"},
    )
    assert res.status_code == 200
    return res.json()["data"]["token"]


def test_mine_summary_window_and_status_copy(db, frozen_now):
    student = _user(db, "sum_student", "student")
    other = _user(db, "sum_other", "student")
    lab = _lab(db)
    today = frozen_now.strftime("%Y-%m-%d")
    day7 = (parse_date(today) + timedelta(days=6)).strftime("%Y-%m-%d")
    day8 = (parse_date(today) + timedelta(days=7)).strftime("%Y-%m-%d")
    yesterday = (parse_date(today) - timedelta(days=1)).strftime("%Y-%m-%d")
    _reservation(db, student, lab, today, 0, start="09:00")
    _reservation(db, student, lab, day7, 1, start="15:00")
    _reservation(db, student, lab, day8, 5)
    _reservation(db, student, lab, yesterday, 0)
    _reservation(db, student, lab, today, 6, start="16:00")
    _reservation(db, other, lab, today, 1, start="12:00")

    client = TestClient(_build_app(db))
    token = _login(client, "sum_student")
    week = client.get(
        "/api/reservation/mine-summary",
        headers={"Authorization": f"Bearer {token}"},
        params={"days": 7},
    ).json()["data"]
    assert week["total"] == 2
    assert [row["status"] for row in week["by_status"]] == [0, 1]
    assert week["by_status"][0]["status_text"] == "待审核"
    assert [row["date"] for row in week["upcoming"]] == [today, day7]
    assert week["upcoming"][1]["next_action"]
    assert "user_id" not in week["upcoming"][0]

    one_day = client.get(
        "/api/reservation/mine-summary",
        headers={"Authorization": f"Bearer {token}"},
        params={"days": 1},
    ).json()["data"]
    assert one_day["total"] == 1

    month = client.get(
        "/api/reservation/mine-summary",
        headers={"Authorization": f"Bearer {token}"},
        params={"days": 30},
    ).json()["data"]
    assert month["total"] == 3


def test_upcoming_caps_at_20(db, frozen_now):
    student = _user(db, "cap_student", "student")
    lab = _lab(db)
    today = frozen_now.strftime("%Y-%m-%d")
    for index in range(21):
        hour = 8 + (index % 10)
        _reservation(db, student, lab, today, 1, start=f"{hour:02d}:{index % 6:02d}")
    client = TestClient(_build_app(db))
    token = _login(client, "cap_student")
    data = client.get(
        "/api/reservation/mine-summary?days=7",
        headers={"Authorization": f"Bearer {token}"},
    ).json()["data"]
    assert data["total"] == 21
    assert len(data["upcoming"]) == 20


def test_no_show_status_ignores_voided_and_old(db, frozen_now):
    student = _user(db, "ns_student", "student")
    other = _user(db, "ns_other", "student")
    lab = _lab(db)
    today = frozen_now.strftime("%Y-%m-%d")
    old = (parse_date(_window_start()) - timedelta(days=1)).strftime("%Y-%m-%d")
    _reservation(db, student, lab, today, 7)
    _reservation(db, student, lab, today, 7, no_show_voided=1)
    _reservation(db, student, lab, old, 7)
    _reservation(db, other, lab, today, 7)

    client = TestClient(_build_app(db))
    token = _login(client, "ns_student")
    data = client.get(
        "/api/reservation/no-show-status",
        headers={"Authorization": f"Bearer {token}"},
    ).json()["data"]
    assert data["count"] == 1
    assert data["limit"] == 2
    assert data["window_days"] == 90
    assert data["window_start"] == _window_start()
    assert data["blocked"] is False
    assert data["remaining"] == 1


def test_mine_lists_all_eight_status_texts(db, frozen_now):
    student = _user(db, "status_student", "student")
    lab = _lab(db)
    today = frozen_now.strftime("%Y-%m-%d")
    for status in range(8):
        hour = 8 + status
        _reservation(db, student, lab, today, status, start=f"{hour:02d}:00")

    client = TestClient(_build_app(db))
    token = _login(client, "status_student")
    data = client.get(
        "/api/reservation/mine",
        headers={"Authorization": f"Bearer {token}"},
        params={"page": 1, "page_size": 20},
    ).json()["data"]
    assert {item["status_text"] for item in data["list"]} == {
        "待审核",
        "已通过",
        "已拒绝",
        "已取消",
        "已过期",
        "使用中",
        "已完成",
        "爽约",
    }
    assert all(item["next_action"] for item in data["list"])


def test_mine_route_is_self_only_and_list_keeps_admin(db, frozen_now):
    admin = _user(db, "list_admin", "admin")
    student = _user(db, "list_student", "student")
    lab = _lab(db)
    today = frozen_now.strftime("%Y-%m-%d")
    _reservation(db, admin, lab, today, 1)
    _reservation(db, student, lab, today, 0, start="12:00")

    client = TestClient(_build_app(db))
    token = _login(client, "list_admin")
    headers = {"Authorization": f"Bearer {token}"}
    admin_list = client.get("/api/reservation/list", headers=headers).json()["data"]
    assert admin_list["total"] == 2
    mine_page = client.get("/api/reservation/mine", headers=headers).json()["data"]
    assert mine_page["total"] == 1
    assert mine_page["list"][0]["user_id"] == admin.id
    assert mine_page["list"][0]["status_text"] == "已通过"
    assert mine_page["list"][0]["next_action"]
    student_token = _login(client, "list_student")
    student_page = client.get(
        "/api/reservation/list",
        headers={"Authorization": f"Bearer {student_token}"},
    ).json()["data"]
    assert student_page["total"] == 1
    assert student_page["list"][0]["user_id"] == student.id
