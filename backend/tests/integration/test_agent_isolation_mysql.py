"""真实 MySQL 下的培训隔离（不连 LLM / MCP）。"""

from __future__ import annotations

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
