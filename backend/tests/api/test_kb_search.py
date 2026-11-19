"""知识库检索路由。"""

from __future__ import annotations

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
from app.models.user import User
from app.services import kb_service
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
    return user


def _login(client: TestClient, username: str) -> str:
    res = client.post(
        "/api/auth/login",
        json={"username": username, "password": "123456"},
    )
    assert res.status_code == 200
    return res.json()["data"]["token"]


def test_student_search_returns_source(db, monkeypatch):
    _user(db, "kb_student", "student")

    def fake_search(query, top_k=2):
        assert query == "爽约几次"
        return [{"source": "爽约与限制.md", "score": 0.77, "content": "累计达到 2 次"}]

    monkeypatch.setattr(kb_service, "search_hits", fake_search)
    client = TestClient(_build_app(db))
    token = _login(client, "kb_student")
    res = client.post(
        "/api/ai/kb/search",
        headers={"Authorization": f"Bearer {token}"},
        json={"query": "  爽约几次  "},
    )
    body = res.json()
    assert res.status_code == 200
    assert body["code"] == 200
    assert body["data"]["has_candidates"] is True
    assert body["data"]["hits"][0]["source"] == "爽约与限制.md"
    assert ":\\" not in res.text
    assert "/data/kb/" not in res.text


def test_no_candidates(db, monkeypatch):
    _user(db, "kb_student2", "student")
    monkeypatch.setattr(kb_service, "search_hits", lambda query, top_k=2: [])
    client = TestClient(_build_app(db))
    token = _login(client, "kb_student2")
    res = client.post(
        "/api/ai/kb/search",
        headers={"Authorization": f"Bearer {token}"},
        json={"query": "量子实验室"},
    )
    assert res.json()["data"]["has_candidates"] is False
    assert res.json()["data"]["hits"] == []


def test_admin_forbidden(db):
    _user(db, "kb_admin", "admin")
    client = TestClient(_build_app(db))
    token = _login(client, "kb_admin")
    res = client.post(
        "/api/ai/kb/search",
        headers={"Authorization": f"Bearer {token}"},
        json={"query": "爽约"},
    )
    assert res.status_code == 200
    assert res.json()["code"] == 403


def test_no_token_401(db):
    client = TestClient(_build_app(db))
    res = client.post("/api/ai/kb/search", json={"query": "爽约"})
    assert res.status_code == 401


def test_bad_query_422(db):
    _user(db, "kb_student3", "student")
    client = TestClient(_build_app(db))
    token = _login(client, "kb_student3")
    headers = {"Authorization": f"Bearer {token}"}
    assert client.post("/api/ai/kb/search", headers=headers, json={"query": "   "}).status_code == 422
    assert client.post("/api/ai/kb/search", headers=headers, json={"query": "问" * 201}).status_code == 422
    assert (
        client.post(
            "/api/ai/kb/search",
            headers=headers,
            json={"query": "爽约", "top_k": 5},
        ).status_code
        == 422
    )


def test_chroma_error_is_unavailable(db, monkeypatch):
    _user(db, "kb_student4", "student")

    def boom(query, top_k=2):
        raise RuntimeError("chroma down")

    monkeypatch.setattr(kb_service, "search_hits", boom)
    client = TestClient(_build_app(db))
    token = _login(client, "kb_student4")
    res = client.post(
        "/api/ai/kb/search",
        headers={"Authorization": f"Bearer {token}"},
        json={"query": "爽约"},
    )
    body = res.json()
    assert res.status_code == 200
    assert body["code"] == 503
    assert body["data"]["reason_code"] == "KB_UNAVAILABLE"
