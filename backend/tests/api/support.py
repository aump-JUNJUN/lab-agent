"""L2 API 测试共享 helper。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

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
from app.utils.password import hash_password
from harness_engineering.api_view.interrupts import NormalizedInterrupt


def build_app(db_session):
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


def make_student(db, username="ai_student") -> User:
    user = User(
        username=username,
        password=hash_password("123456"),
        name="AI同学",
        role="student",
        status=1,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def make_admin(db, username="ai_admin") -> User:
    user = User(
        username=username,
        password=hash_password("123456"),
        name="AI管理员",
        role="admin",
        status=1,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def login(client: TestClient, username: str = "ai_student", password: str = "123456") -> str:
    res = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert res.status_code == 200
    return res.json()["data"]["token"]


def parse_sse(body: str) -> list[dict]:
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


def patch_loader(monkeypatch, loader):
    import harness_engineering.api_view as api_view

    monkeypatch.setattr(api_view, "get_agent_loader", lambda: loader)


def make_pending(
    *,
    interrupt_type="reservation_create",
    allowed=("approve", "reject"),
    created_at=None,
    summary="请核对预约信息：\n- 实验室：化学实验室\n\n确认办理吗？",
    interrupt_id="int-1",
    mode="batched",
):
    return NormalizedInterrupt(
        interrupt_id=interrupt_id,
        mode=mode,
        interrupt_type=interrupt_type,
        action_names=(interrupt_type,),
        action_count=1,
        allowed_decisions=allowed,
        summary=summary,
        summary_synthesized=False,
        created_at=created_at or datetime.now(timezone.utc),
    )


def patch_pending(monkeypatch, mapping):
    import harness_engineering.api_view.interrupts as interrupts_mod

    async def fake(key):
        return mapping.get(key)

    monkeypatch.setattr(interrupts_mod, "load_pending_interrupt", fake)


def enable_trace(monkeypatch, tmp_path):
    monkeypatch.setenv("LAB_AGENT_TRACE_ENABLED", "true")
    monkeypatch.setenv("LAB_AGENT_TRACE_DIR", str(tmp_path))
    from harness_engineering.api_view.trace_recorder import reset_trace_writer

    reset_trace_writer()


def trace_lines(tmp_path) -> list[str]:
    lines = []
    for path in tmp_path.glob("*.jsonl"):
        lines.extend(path.read_text(encoding="utf-8").splitlines())
    return lines
