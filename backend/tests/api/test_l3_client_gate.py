"""L3.5 旧前端门禁：只在写通道全开时要求 client=\"l3\"。"""

from __future__ import annotations

import json

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

import app.api.ai as ai_api
from app.api import api
from app.common.exceptions import (
    BusinessException,
    bussiness_excpetion_hadler,
    global_excpetion_hadler,
    http_excpetion_hadler,
    validation_excpetion_hadler,
)
from app.config import settings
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


def _student(db) -> User:
    user = User(
        username="gate_student",
        password=hash_password("123456"),
        name="门禁同学",
        role="student",
        status=1,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _admin(db) -> User:
    user = User(
        username="gate_admin",
        password=hash_password("123456"),
        name="门禁管理员",
        role="admin",
        status=1,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _login(client: TestClient, username: str = "gate_student") -> str:
    res = client.post(
        "/api/auth/login",
        json={"username": username, "password": "123456"},
    )
    assert res.status_code == 200
    return res.json()["data"]["token"]


def _parse_sse(body: str) -> list[dict]:
    events = []
    for block in body.split("\n\n"):
        line = next(
            (
                ln.strip()
                for ln in block.split("\n")
                if ln.strip().startswith("data:")
            ),
            None,
        )
        if not line:
            continue
        events.append(json.loads(line[5:].strip()))
    return events


def _fake_turn_response(calls):
    async def fake(**kwargs):
        calls.append(kwargs)

        async def event_gen():
            yield ai_api._sse_line(
                {"type": "done", "thread_id": "t1", "interrupted": False}
            )

        return StreamingResponse(
            event_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"},
        )

    return fake


def _set_flags(monkeypatch, *, agent=True, write=False, http=False):
    monkeypatch.setattr(settings, "LAB_AGENT_ENABLED", agent)
    monkeypatch.setattr(settings, "LAB_AGENT_WRITE_ENABLED", write)
    monkeypatch.setattr(settings, "LAB_AGENT_WRITE_HTTP_ENABLED", http)


def _stream_chat(client, token, payload):
    with client.stream(
        "POST",
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json=payload,
    ) as res:
        assert res.status_code == 200
        return "".join(res.iter_text())


def test_no_token_401(db):
    client = TestClient(_build_app(db))
    res = client.post(
        "/api/ai/chat/stream",
        json={"messages": [{"role": "user", "content": "hi"}]},
    )
    assert res.status_code == 401


def test_admin_forbidden_before_gate(db, monkeypatch):
    _set_flags(monkeypatch, agent=True, write=True, http=True)
    calls = []
    monkeypatch.setattr(ai_api, "_turn_response", _fake_turn_response(calls))
    _admin(db)
    client = TestClient(_build_app(db))
    token = _login(client, username="gate_admin")

    res = client.post(
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={"messages": [{"role": "user", "content": "hi"}]},
    )

    assert res.status_code == 200
    assert "text/event-stream" not in res.headers.get("content-type", "")
    assert res.json()["code"] == 403
    assert calls == []


def test_write_disabled_old_client_allowed(db, monkeypatch):
    _set_flags(monkeypatch, agent=True, write=False, http=False)
    calls = []
    monkeypatch.setattr(ai_api, "_turn_response", _fake_turn_response(calls))
    _student(db)
    client = TestClient(_build_app(db))
    token = _login(client)

    body = _stream_chat(
        client,
        token,
        {"messages": [{"role": "user", "content": "hi"}]},
    )

    events = _parse_sse(body)
    assert events[-1]["type"] == "done"
    assert len(calls) == 1
    assert not any(e.get("error_code") == "CLIENT_UPGRADE_REQUIRED" for e in events)


def test_write_enabled_http_off_old_client(db, monkeypatch):
    _set_flags(monkeypatch, agent=True, write=True, http=False)
    calls = []
    monkeypatch.setattr(ai_api, "_turn_response", _fake_turn_response(calls))
    _student(db)
    client = TestClient(_build_app(db))
    token = _login(client)

    body = _stream_chat(
        client,
        token,
        {"messages": [{"role": "user", "content": "hi"}]},
    )

    events = _parse_sse(body)
    assert events == [
        {"type": "error", "error_code": "WRITE_CHANNEL_NOT_READY"}
    ]
    assert calls == []


def test_agent_disabled_precedes_gate(db, monkeypatch):
    _set_flags(monkeypatch, agent=False, write=True, http=True)
    calls = []
    monkeypatch.setattr(ai_api, "_turn_response", _fake_turn_response(calls))
    _student(db)
    client = TestClient(_build_app(db))
    token = _login(client)

    body = _stream_chat(
        client,
        token,
        {"messages": [{"role": "user", "content": "hi"}]},
    )

    events = _parse_sse(body)
    assert events == [{"type": "error", "error_code": "AGENT_DISABLED"}]
    assert "message" not in events[0]
    assert calls == []


def test_write_ready_old_client_blocked(db, monkeypatch):
    _set_flags(monkeypatch, agent=True, write=True, http=True)
    calls = []
    monkeypatch.setattr(ai_api, "_turn_response", _fake_turn_response(calls))
    _student(db)
    client = TestClient(_build_app(db))
    token = _login(client)

    body = _stream_chat(
        client,
        token,
        {"messages": [{"role": "user", "content": "hi"}]},
    )

    events = _parse_sse(body)
    assert events == [
        {
            "type": "error",
            "error_code": "CLIENT_UPGRADE_REQUIRED",
            "message": "页面版本过旧，请刷新后重试",
        }
    ]
    assert "gate_student" not in body
    assert "t1" not in body
    assert calls == []


def test_write_ready_null_client_blocked(db, monkeypatch):
    _set_flags(monkeypatch, agent=True, write=True, http=True)
    calls = []
    monkeypatch.setattr(ai_api, "_turn_response", _fake_turn_response(calls))
    _student(db)
    client = TestClient(_build_app(db))
    token = _login(client)

    body = _stream_chat(
        client,
        token,
        {
            "messages": [{"role": "user", "content": "hi"}],
            "client": None,
        },
    )

    events = _parse_sse(body)
    assert events[0]["error_code"] == "CLIENT_UPGRADE_REQUIRED"
    assert calls == []


def test_write_ready_l3_allowed(db, monkeypatch):
    _set_flags(monkeypatch, agent=True, write=True, http=True)
    calls = []
    monkeypatch.setattr(ai_api, "_turn_response", _fake_turn_response(calls))
    _student(db)
    client = TestClient(_build_app(db))
    token = _login(client)

    body = _stream_chat(
        client,
        token,
        {
            "messages": [{"role": "user", "content": "hi"}],
            "client": "l3",
        },
    )

    events = _parse_sse(body)
    assert events[-1]["type"] == "done"
    assert len(calls) == 1
    assert not any(e.get("error_code") == "CLIENT_UPGRADE_REQUIRED" for e in events)


def test_unknown_client_422(db, monkeypatch):
    _set_flags(monkeypatch, agent=True, write=True, http=True)
    calls = []
    monkeypatch.setattr(ai_api, "_turn_response", _fake_turn_response(calls))
    _student(db)
    client = TestClient(_build_app(db))
    token = _login(client)

    res = client.post(
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "messages": [{"role": "user", "content": "hi"}],
            "client": "l4",
        },
    )

    assert res.status_code == 422
    assert calls == []


def test_stream_rejects_resume_field(db, monkeypatch):
    """L5.0：stream body 不得带 resume（422），与 client 门禁无关。"""
    _set_flags(monkeypatch, agent=True, write=True, http=True)
    calls = []
    monkeypatch.setattr(ai_api, "_turn_response", _fake_turn_response(calls))
    _student(db)
    client = TestClient(_build_app(db))
    token = _login(client)

    res = client.post(
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "thread_id": "t1",
            "resume": {"type": "approve"},
            "client": "l3",
        },
    )

    assert res.status_code == 422
    assert calls == []


def test_resume_endpoint_does_not_require_client(db, monkeypatch):
    _set_flags(monkeypatch, agent=True, write=True, http=True)
    calls = []
    monkeypatch.setattr(ai_api, "_turn_response", _fake_turn_response(calls))
    _student(db)
    client = TestClient(_build_app(db))
    token = _login(client)

    with client.stream(
        "POST",
        "/api/ai/chat/t1/resume",
        headers={"Authorization": f"Bearer {token}"},
        json={"type": "approve"},
    ) as res:
        assert res.status_code == 200
        body = "".join(res.iter_text())

    events = _parse_sse(body)
    assert events[-1]["type"] == "done"
    assert len(calls) == 1
    assert calls[0]["resume"].type == "approve"
