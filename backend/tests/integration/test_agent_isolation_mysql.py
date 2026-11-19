"""真实 MySQL 下的培训隔离（不连 LLM / MCP）。"""

from __future__ import annotations

from datetime import date

import pytest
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
from app.models.equipment import Equipment
from app.models.lab import Lab
from app.models.reservation import Reservation
from app.models.training import TrainingRecord
from app.models.user import User
from app.utils.password import hash_password

pytestmark = pytest.mark.integration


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


def _seed(db):
    admin = User(
        username="iso_admin",
        password=hash_password("123456"),
        name="隔离管理员",
        role="admin",
        status=1,
    )
    student_a = User(
        username="iso_a",
        password=hash_password("123456"),
        name="学生甲",
        role="student",
        status=1,
    )
    student_b = User(
        username="iso_b",
        password=hash_password("123456"),
        name="学生乙",
        role="student",
        status=1,
    )
    db.add_all([admin, student_a, student_b])
    db.commit()
    for u in (admin, student_a, student_b):
        db.refresh(u)

    lab = Lab(
        name="隔离实验室",
        capacity=10,
        open_time="08:00",
        close_time="18:00",
        status=1,
        type="shared",
    )
    db.add(lab)
    db.commit()
    db.refresh(lab)

    eq_a = Equipment(lab_id=lab.id, name="甲设备示波器", quantity=1, status=1)
    eq_b = Equipment(lab_id=lab.id, name="乙设备光谱仪", quantity=1, status=1)
    db.add_all([eq_a, eq_b])
    db.commit()
    db.refresh(eq_a)
    db.refresh(eq_b)

    rec_a = TrainingRecord(
        user_id=student_a.id,
        equipment_id=eq_a.id,
        passed_at="2026-01-01",
        expires_at="2027-01-01",
        remark="A培训",
        created_by=admin.id,
    )
    rec_b = TrainingRecord(
        user_id=student_b.id,
        equipment_id=eq_b.id,
        passed_at="2026-02-01",
        expires_at="2027-02-01",
        remark="B培训",
        created_by=admin.id,
    )
    db.add_all([rec_a, rec_b])
    db.commit()
    db.refresh(rec_a)
    db.refresh(rec_b)

    return {
        "admin": admin,
        "a": student_a,
        "b": student_b,
        "rec_a": rec_a,
        "rec_b": rec_b,
        "eq_a": eq_a,
        "eq_b": eq_b,
    }


def _login(client: TestClient, username: str) -> str:
    res = client.post(
        "/api/auth/login",
        json={"username": username, "password": "123456"},
    )
    assert res.status_code == 200, res.text
    return res.json()["data"]["token"]


def _my_ids(client: TestClient, token: str) -> set[int]:
    res = client.get(
        "/api/training/my",
        headers={"Authorization": f"Bearer {token}"},
        params={"page": 1, "page_size": 50},
    )
    assert res.status_code == 200
    payload = res.json()
    assert payload["code"] == 200
    items = (payload.get("data") or {}).get("list") or []
    return {int(item["id"]) for item in items}


def test_ab_training_sets_isolated(db):
    seed = _seed(db)
    client = TestClient(_build_app(db))
    token_a = _login(client, "iso_a")
    token_b = _login(client, "iso_b")

    a_ids = _my_ids(client, token_a)
    b_ids = _my_ids(client, token_b)
    assert a_ids == {seed["rec_a"].id}
    assert b_ids == {seed["rec_b"].id}
    assert not (a_ids & b_ids)


def test_a_cannot_see_b_record_existence_via_my(db):
    """学生只有 /my；B 的记录 ID 不会出现在 A 的列表里（不泄露）。"""
    seed = _seed(db)
    client = TestClient(_build_app(db))
    token_a = _login(client, "iso_a")
    a_ids = _my_ids(client, token_a)
    assert seed["rec_b"].id not in a_ids


def test_admin_sees_ab_student_cannot_list(db):
    seed = _seed(db)
    client = TestClient(_build_app(db))
    admin_token = _login(client, "iso_admin")
    student_token = _login(client, "iso_a")

    listed = client.get(
        "/api/training/list",
        headers={"Authorization": f"Bearer {admin_token}"},
        params={"page": 1, "page_size": 50},
    )
    assert listed.status_code == 200
    payload = listed.json()
    assert payload["code"] == 200
    ids = {int(item["id"]) for item in payload["data"]["list"]}
    assert seed["rec_a"].id in ids
    assert seed["rec_b"].id in ids

    forbidden = client.get(
        "/api/training/list",
        headers={"Authorization": f"Bearer {student_token}"},
        params={"page": 1, "page_size": 50},
    )
    assert forbidden.status_code == 200
    body = forbidden.json()
    assert body.get("code") == 403


def test_no_token_my_401(db):
    _seed(db)
    client = TestClient(_build_app(db))
    res = client.get("/api/training/my", params={"page": 1, "page_size": 10})
    assert res.status_code == 401


def test_pagination_total_only_own(db):
    seed = _seed(db)
    # 再给 A 多一条，确认 total 只统计本人
    extra = TrainingRecord(
        user_id=seed["a"].id,
        equipment_id=seed["eq_a"].id,
        passed_at="2026-03-01",
        expires_at="2027-03-01",
        created_by=seed["admin"].id,
    )
    db.add(extra)
    db.commit()

    client = TestClient(_build_app(db))
    token_a = _login(client, "iso_a")
    res = client.get(
        "/api/training/my",
        headers={"Authorization": f"Bearer {token_a}"},
        params={"page": 1, "page_size": 10},
    )
    data = res.json()["data"]
    assert data["total"] == 2
    assert {int(item["id"]) for item in data["list"]} == {
        seed["rec_a"].id,
        extra.id,
    }


def test_repeated_ab_queries_no_cross(db):
    """连续 5 轮 A/B 交错查询无交叉。

    真并发线程会与同文件套件里的 InnoDB 用例抢连接池，这里用确定性交错轮次举证隔离；
    活体冒烟 `smoke_l0_isolation.py` 再做真实并发 5 轮。
    """
    seed = _seed(db)
    client = TestClient(_build_app(db))
    token_a = _login(client, "iso_a")
    token_b = _login(client, "iso_b")
    expect_a = {seed["rec_a"].id}
    expect_b = {seed["rec_b"].id}

    for _ in range(5):
        assert _my_ids(client, token_a) == expect_a
        assert _my_ids(client, token_b) == expect_b


def _reservation(db, user, lab, status: int, *, voided: int = 0, start: str = "10:00"):
    item = Reservation(
        user_id=user.id,
        lab_id=lab.id,
        date=date.today().isoformat(),
        start_time=start,
        end_time="11:00",
        purpose="personal",
        people_count=1,
        status=status,
        no_show_voided=voided,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def test_ab_reservation_and_no_show_isolated(db):
    """预约分页、近期概览和爽约次数都只看当前用户。"""
    seed = _seed(db)
    lab = Lab(
        name="隔离预约实验室",
        capacity=10,
        open_time="08:00",
        close_time="18:00",
        status=1,
        type="shared",
    )
    db.add(lab)
    db.commit()
    db.refresh(lab)
    res_a = _reservation(db, seed["a"], lab, 1, start="09:00")
    no_show_a = _reservation(db, seed["a"], lab, 7, start="13:00")
    res_b = _reservation(db, seed["b"], lab, 1, start="15:00")
    voided_b = _reservation(db, seed["b"], lab, 7, voided=1, start="16:00")
    res_admin = _reservation(db, seed["admin"], lab, 1, start="17:00")

    client = TestClient(_build_app(db))
    token_a = _login(client, "iso_a")
    token_b = _login(client, "iso_b")
    token_admin = _login(client, "iso_admin")

    def mine_ids(token: str) -> set[int]:
        res = client.get(
            "/api/reservation/mine",
            headers={"Authorization": f"Bearer {token}"},
            params={"page": 1, "page_size": 50},
        )
        assert res.status_code == 200
        data = res.json()["data"]
        return {int(item["id"]) for item in data["list"]}

    def summary_ids(token: str) -> set[int]:
        res = client.get(
            "/api/reservation/mine-summary",
            headers={"Authorization": f"Bearer {token}"},
            params={"days": 7},
        )
        data = res.json()["data"]
        return {int(item["id"]) for item in data["upcoming"]}

    def no_show_count(token: str) -> int:
        res = client.get(
            "/api/reservation/no-show-status",
            headers={"Authorization": f"Bearer {token}"},
        )
        return int(res.json()["data"]["count"])

    expect_a = {res_a.id, no_show_a.id}
    expect_b = {res_b.id, voided_b.id}
    for _ in range(5):
        assert mine_ids(token_a) == expect_a
        assert mine_ids(token_b) == expect_b
        assert summary_ids(token_a) == {res_a.id}
        assert summary_ids(token_b) == {res_b.id}
        assert no_show_count(token_a) == 1
        assert no_show_count(token_b) == 0

    assert mine_ids(token_admin) == {res_admin.id}
    listed = client.get(
        "/api/reservation/list",
        headers={"Authorization": f"Bearer {token_admin}"},
        params={"page": 1, "page_size": 50},
    ).json()["data"]
    listed_ids = {int(item["id"]) for item in listed["list"]}
    assert {res_a.id, no_show_a.id, res_b.id, voided_b.id, res_admin.id} <= listed_ids


def test_reservation_mine_requires_token(db):
    _seed(db)
    client = TestClient(_build_app(db))
    assert client.get("/api/reservation/mine").status_code == 401
    assert client.get("/api/reservation/no-show-status").status_code == 401
