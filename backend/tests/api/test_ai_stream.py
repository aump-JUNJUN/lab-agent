"""AI chat/stream 路由级测试。"""

from __future__ import annotations

import json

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
        username="ai_student",
        password=hash_password("123456"),
        name="AI同学",
        role="student",
        status=1,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _admin(db) -> User:
    user = User(
        username="ai_admin",
        password=hash_password("123456"),
        name="AI管理员",
        role="admin",
        status=1,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _login(client: TestClient, username: str = "ai_student") -> str:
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


def test_no_token_401(db):
    client = TestClient(_build_app(db))
    res = client.post(
        "/api/ai/chat/stream",
        json={"messages": [{"role": "user", "content": "hi"}]},
    )
    assert res.status_code == 401


def test_extra_field_422(db):
    _student(db)
    client = TestClient(_build_app(db))
    token = _login(client)
    res = client.post(
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "messages": [{"role": "user", "content": "hi"}],
            "user_id": 1,
        },
    )
    assert res.status_code == 422


def test_last_not_user_422(db):
    _student(db)
    client = TestClient(_build_app(db))
    token = _login(client)
    res = client.post(
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "messages": [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "hello"},
            ]
        },
    )
    assert res.status_code == 422


def test_switch_off_placeholder(db):
    settings.LAB_AGENT_ENABLED = False
    _student(db)
    client = TestClient(_build_app(db))
    token = _login(client)
    with client.stream(
        "POST",
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={"messages": [{"role": "user", "content": "今天开放吗"}]},
    ) as res:
        assert res.status_code == 200
        assert "text/event-stream" in res.headers["content-type"]
        body = "".join(res.iter_text())
    events = _parse_sse(body)
    assert len(events) == 1
    assert events[0]["type"] == "error"
    assert "Harness" in events[0]["message"]


def test_admin_rejected_with_403_json(db):
    """admin 在入口被拒：HTTP 200 + BusinessException code=403，不是 SSE。"""
    settings.LAB_AGENT_ENABLED = False
    _admin(db)
    client = TestClient(_build_app(db))
    token = _login(client, username="ai_admin")
    res = client.post(
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={"messages": [{"role": "user", "content": "我的培训记录"}]},
    )
    assert res.status_code == 200
    assert "text/event-stream" not in res.headers.get("content-type", "")
    payload = res.json()
    assert payload["code"] == 403
    assert "角色" in payload["message"]


def test_enabled_agent_unavailable(db, monkeypatch):
    settings.LAB_AGENT_ENABLED = True
    _student(db)
    client = TestClient(_build_app(db))
    token = _login(client)

    from harness_engineering.agent.schema import AgentUnavailable
    from harness_engineering.api_view import agent_loader as loader_mod

    class FakeLoader:
        async def get(self, ctx, token):
            raise AgentUnavailable("业务工具暂不可用，请稍后重试")

        def invalidate(self, ctx, token):
            return None

    monkeypatch.setattr(
        "harness_engineering.api_view.get_agent_loader", lambda: FakeLoader()
    )
    # ai.py 内 from get_agent_loader — 也 patch 路由模块引用路径
    monkeypatch.setattr(
        "app.api.ai.get_agent_loader",
        lambda: FakeLoader(),
        raising=False,
    )

    # 由于 ai.py 是函数内 import，patch harness_engineering.api_view.get_agent_loader
    import harness_engineering.api_view as api_view

    monkeypatch.setattr(api_view, "get_agent_loader", lambda: FakeLoader())

    with client.stream(
        "POST",
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={"messages": [{"role": "user", "content": "有哪些实验室"}]},
    ) as res:
        assert res.status_code == 200
        body = "".join(res.iter_text())
    events = _parse_sse(body)
    assert events[0]["type"] == "status"
    assert any(e.get("type") == "error" for e in events)
    assert not any(e.get("type") == "done" for e in events)
    # 清理，避免污染其它用例
    settings.LAB_AGENT_ENABLED = False


def test_enabled_success_event_order(db, monkeypatch):
    settings.LAB_AGENT_ENABLED = True
    _student(db)
    client = TestClient(_build_app(db))
    token = _login(client)

    class FakeAgent:
        async def astream_events(self, inputs, version="v2"):
            from langchain_core.messages import AIMessage

            yield {
                "event": "on_chat_model_stream",
                "name": "model",
                "run_id": "1",
                "data": {"chunk": AIMessage(content="实验室A")},
                "metadata": {
                    "langgraph_checkpoint_ns": "",
                    "langgraph_node": "model",
                },
            }

    class FakeLoader:
        async def get(self, ctx, token):
            return FakeAgent()

        def invalidate(self, ctx, token):
            return None

    import harness_engineering.api_view as api_view

    monkeypatch.setattr(api_view, "get_agent_loader", lambda: FakeLoader())

    with client.stream(
        "POST",
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={"messages": [{"role": "user", "content": "有哪些实验室"}]},
    ) as res:
        assert res.status_code == 200
        body = "".join(res.iter_text())
    events = _parse_sse(body)
    types = [e["type"] for e in events]
    assert types[0] == "status"
    assert "正在准备" in events[0]["message"]
    assert types[1] == "status"
    assert any(e["type"] == "token" for e in events)
    assert types[-1] == "done"
    settings.LAB_AGENT_ENABLED = False
