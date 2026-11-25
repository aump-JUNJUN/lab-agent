"""L2.5/L2.7 API：stream resume、/resume、/state。假 Agent，不连 LLM。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from app.config import settings
from tests.api.support import (
    build_app,
    enable_trace,
    login,
    make_admin,
    make_pending,
    make_student,
    parse_sse,
    patch_loader,
    patch_pending,
    trace_lines,
)


class _ResumeAgent:
    def __init__(self, events=None):
        self.events = events or [
            (
                (),
                "values",
                {"messages": [AIMessage(content="已提交")]},
            )
        ]
        self.inputs = None

    async def aget_state(self, config):
        return SimpleNamespace(values={}, interrupts=(), created_at=None)

    async def astream(self, inputs, **kwargs):
        self.inputs = inputs
        for item in self.events:
            yield item


class _ResumeLoader:
    def __init__(self, agent=None):
        self.agent = agent or _ResumeAgent()
        self.built = 0

    async def get(self, ctx, token):
        self.built += 1
        return self.agent

    def invalidate(self, ctx, token):
        return None


def _flags_on(monkeypatch=None):
    settings.LAB_AGENT_ENABLED = True
    settings.LAB_AGENT_WRITE_ENABLED = True
    settings.LAB_AGENT_WRITE_HTTP_ENABLED = True
    settings.LAB_AGENT_CHECKPOINTER_ENABLED = True


def _flags_off():
    settings.LAB_AGENT_ENABLED = False
    settings.LAB_AGENT_WRITE_ENABLED = False
    settings.LAB_AGENT_WRITE_HTTP_ENABLED = False
    settings.LAB_AGENT_CHECKPOINTER_ENABLED = None


def _stream_body(client, token, payload):
    # L3.5 起写通道全开要求 client="l3"；本文件测的是 L2 协议行为，默认补齐新前端声明。
    body = dict(payload)
    body.setdefault("client", "l3")
    with client.stream(
        "POST",
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json=body,
    ) as res:
        return "".join(res.iter_text())


def _resume_body(client, token, thread_id, payload):
    with client.stream(
        "POST",
        f"/api/ai/chat/{thread_id}/resume",
        headers={"Authorization": f"Bearer {token}"},
        json=payload,
    ) as res:
        return "".join(res.iter_text())


# ----- /chat/stream resume -----


def test_stream_resume_requires_write_http(db, monkeypatch):
    settings.LAB_AGENT_ENABLED = True
    settings.LAB_AGENT_WRITE_ENABLED = True
    settings.LAB_AGENT_WRITE_HTTP_ENABLED = False
    make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    loader = _ResumeLoader()
    patch_loader(monkeypatch, loader)
    body = _stream_body(
        client,
        token,
        {"thread_id": "t1", "resume": {"type": "approve"}},
    )
    events = parse_sse(body)
    assert events[0]["error_code"] == "WRITE_CHANNEL_NOT_READY"
    assert loader.built == 0
    _flags_off()


def test_stream_resume_requires_thread_id(db, monkeypatch):
    _flags_on(monkeypatch)
    make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    res = client.post(
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={"resume": {"type": "approve"}},
    )
    assert res.status_code == 422
    _flags_off()


def test_stream_resume_rejects_messages(db, monkeypatch):
    _flags_on(monkeypatch)
    make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    res = client.post(
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "thread_id": "t1",
            "messages": [{"role": "user", "content": "hi"}],
            "resume": {"type": "approve"},
        },
    )
    assert res.status_code == 422
    _flags_off()


def test_stream_approve_body_rejected_message(db, monkeypatch):
    _flags_on(monkeypatch)
    make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    res = client.post(
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "thread_id": "t1",
            "resume": {"type": "approve", "message": "附言"},
        },
    )
    assert res.status_code == 422
    _flags_off()


def test_stream_edit_without_args(db, monkeypatch):
    _flags_on(monkeypatch)
    make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    res = client.post(
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={"thread_id": "t1", "resume": {"type": "edit"}},
    )
    assert res.status_code == 422
    _flags_off()


def test_stream_resume_no_pending(db, monkeypatch):
    _flags_on(monkeypatch)
    user = make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    patch_pending(monkeypatch, {})
    patch_loader(monkeypatch, _ResumeLoader())
    body = _stream_body(
        client,
        token,
        {"thread_id": "t1", "resume": {"type": "approve"}},
    )
    events = parse_sse(body)
    assert any(e.get("error_code") == "NO_PENDING_INTERRUPT" for e in events)
    _flags_off()


def test_stream_resume_expired(db, monkeypatch):
    _flags_on(monkeypatch)
    user = make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    key = f"{user.id}:t1"
    patch_pending(
        monkeypatch,
        {
            key: make_pending(
                created_at=datetime.now(timezone.utc) - timedelta(days=1)
            )
        },
    )
    patch_loader(monkeypatch, _ResumeLoader())
    body = _stream_body(
        client,
        token,
        {"thread_id": "t1", "resume": {"type": "approve"}},
    )
    events = parse_sse(body)
    assert any(e.get("error_code") == "INTERRUPT_EXPIRED" for e in events)
    _flags_off()


def test_stream_resume_edit_not_allowed(db, monkeypatch):
    _flags_on(monkeypatch)
    user = make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    key = f"{user.id}:t1"
    patch_pending(monkeypatch, {key: make_pending()})
    loader = _ResumeLoader()
    patch_loader(monkeypatch, loader)
    body = _stream_body(
        client,
        token,
        {
            "thread_id": "t1",
            "resume": {"type": "edit", "args": {"lab_id": 2}},
        },
    )
    events = parse_sse(body)
    assert any(e.get("error_code") == "DECISION_NOT_ALLOWED" for e in events)
    assert loader.agent.inputs is None
    _flags_off()


def test_stream_resume_approve_calls_command(db, monkeypatch):
    from langgraph.types import Command

    _flags_on(monkeypatch)
    user = make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    key = f"{user.id}:t1"
    patch_pending(monkeypatch, {key: make_pending()})
    loader = _ResumeLoader()
    patch_loader(monkeypatch, loader)
    body = _stream_body(
        client,
        token,
        {"thread_id": "t1", "resume": {"type": "approve"}},
    )
    events = parse_sse(body)
    assert isinstance(loader.agent.inputs, Command)
    assert events[-1]["type"] == "done"
    assert events[-1]["interrupted"] is False
    _flags_off()


def test_stream_normal_on_pending(db, monkeypatch):
    _flags_on(monkeypatch)
    user = make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    key = f"{user.id}:t1"
    patch_pending(monkeypatch, {key: make_pending()})
    patch_loader(monkeypatch, _ResumeLoader())
    body = _stream_body(
        client,
        token,
        {
            "thread_id": "t1",
            "messages": [{"role": "user", "content": "继续聊"}],
        },
    )
    events = parse_sse(body)
    assert any(e.get("error_code") == "PENDING_INTERRUPT" for e in events)
    _flags_off()


# ----- /resume -----


def test_resume_no_token_401(db):
    client = TestClient(build_app(db))
    res = client.post("/api/ai/chat/t1/resume", json={"type": "approve"})
    assert res.status_code == 401


def test_resume_admin_403(db, monkeypatch):
    _flags_on(monkeypatch)
    make_admin(db)
    client = TestClient(build_app(db))
    token = login(client, username="ai_admin")
    res = client.post(
        "/api/ai/chat/t1/resume",
        headers={"Authorization": f"Bearer {token}"},
        json={"type": "approve"},
    )
    assert res.json()["code"] == 403
    _flags_off()


def test_resume_write_http_off(db, monkeypatch):
    settings.LAB_AGENT_ENABLED = True
    settings.LAB_AGENT_WRITE_ENABLED = True
    settings.LAB_AGENT_WRITE_HTTP_ENABLED = False
    make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    body = _resume_body(client, token, "t1", {"type": "approve"})
    events = parse_sse(body)
    assert events[0]["error_code"] == "WRITE_CHANNEL_NOT_READY"
    _flags_off()


def test_resume_checkpointer_off(db, monkeypatch):
    settings.LAB_AGENT_ENABLED = True
    settings.LAB_AGENT_WRITE_ENABLED = True
    settings.LAB_AGENT_WRITE_HTTP_ENABLED = True
    settings.LAB_AGENT_CHECKPOINTER_ENABLED = False
    make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    patch_loader(monkeypatch, _ResumeLoader())
    body = _resume_body(client, token, "t1", {"type": "approve"})
    events = parse_sse(body)
    # 没开 checkpointer 时 resume 拿不到 config，适配器回 CHECKPOINTER_UNAVAILABLE。
    assert any(e.get("error_code") == "CHECKPOINTER_UNAVAILABLE" for e in events)
    _flags_off()


def test_resume_agent_disabled(db, monkeypatch):
    settings.LAB_AGENT_ENABLED = False
    settings.LAB_AGENT_WRITE_ENABLED = True
    settings.LAB_AGENT_WRITE_HTTP_ENABLED = True
    make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    body = _resume_body(client, token, "t1", {"type": "approve"})
    events = parse_sse(body)
    assert events[0]["error_code"] == "AGENT_DISABLED"
    _flags_off()


def test_resume_body_extra_field_422(db, monkeypatch):
    _flags_on(monkeypatch)
    make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    res = client.post(
        "/api/ai/chat/t1/resume",
        headers={"Authorization": f"Bearer {token}"},
        json={"type": "approve", "user_id": 4},
    )
    assert res.status_code == 422
    _flags_off()


def test_resume_invalid_thread_id(db, monkeypatch):
    _flags_on(monkeypatch)
    make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    body = _resume_body(client, token, "a b", {"type": "approve"})
    events = parse_sse(body)
    assert any(e.get("error_code") == "INVALID_THREAD_ID" for e in events)
    _flags_off()


def test_resume_approve_once(db, monkeypatch, tmp_path):
    from langgraph.types import Command

    _flags_on(monkeypatch)
    enable_trace(monkeypatch, tmp_path)
    user = make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    key = f"{user.id}:t1"
    patch_pending(monkeypatch, {key: make_pending()})
    loader = _ResumeLoader()
    patch_loader(monkeypatch, loader)
    body = _resume_body(client, token, "t1", {"type": "approve"})
    events = parse_sse(body)
    assert events[-1]["interrupted"] is False
    assert isinstance(loader.agent.inputs, Command)
    lines = trace_lines(tmp_path)
    assert lines
    rec = json.loads(lines[-1])
    assert rec["turn_kind"] == "resume"
    assert rec["resume"]["type"] == "approve"
    _flags_off()


def test_resume_duplicate(db, monkeypatch):
    _flags_on(monkeypatch)
    user = make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    key = f"{user.id}:t1"
    store = {key: make_pending()}

    async def fake(k):
        return store.get(k)

    import harness_engineering.api_view.interrupts as interrupts_mod

    monkeypatch.setattr(interrupts_mod, "load_pending_interrupt", fake)
    loader = _ResumeLoader()
    patch_loader(monkeypatch, loader)
    body1 = _resume_body(client, token, "t1", {"type": "approve"})
    assert parse_sse(body1)[-1]["type"] == "done"
    store.pop(key)
    body2 = _resume_body(client, token, "t1", {"type": "approve"})
    assert any(e.get("error_code") == "NO_PENDING_INTERRUPT" for e in parse_sse(body2))
    _flags_off()


def test_resume_reject_passes_message(db, monkeypatch, tmp_path):
    from langgraph.types import Command

    _flags_on(monkeypatch)
    enable_trace(monkeypatch, tmp_path)
    user = make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    key = f"{user.id}:t1"
    patch_pending(monkeypatch, {key: make_pending()})
    loader = _ResumeLoader()
    patch_loader(monkeypatch, loader)
    body = _resume_body(
        client, token, "t1", {"type": "reject", "message": "改成 3 人"}
    )
    assert parse_sse(body)[-1]["type"] == "done"
    assert isinstance(loader.agent.inputs, Command)
    assert loader.agent.inputs.resume["decisions"][0]["message"] == "改成 3 人"
    rec = json.loads(trace_lines(tmp_path)[-1])
    assert "改成 3 人" not in json.dumps(rec, ensure_ascii=False)
    _flags_off()


def test_resume_thread_busy(db, monkeypatch):
    from harness_engineering.api_view.thread_locks import ThreadBusy

    _flags_on(monkeypatch)
    user = make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    key = f"{user.id}:t1"
    patch_pending(monkeypatch, {key: make_pending()})
    patch_loader(monkeypatch, _ResumeLoader())

    import harness_engineering.api_view.thread_locks as locks_mod
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def busy(*args, **kwargs):
        raise ThreadBusy(key)
        yield  # pragma: no cover

    monkeypatch.setattr(locks_mod, "thread_turn", busy)
    body = _resume_body(client, token, "t1", {"type": "approve"})
    events = parse_sse(body)
    assert any(e.get("error_code") == "THREAD_BUSY" for e in events)
    _flags_off()


# ----- /state -----


def test_state_no_token_401(db):
    client = TestClient(build_app(db))
    res = client.get("/api/ai/chat/t1/state")
    assert res.status_code == 401


def test_state_admin_403(db, monkeypatch):
    _flags_on(monkeypatch)
    make_admin(db)
    client = TestClient(build_app(db))
    token = login(client, username="ai_admin")
    res = client.get(
        "/api/ai/chat/t1/state",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.json()["code"] == 403
    _flags_off()


def test_state_agent_disabled_409(db, monkeypatch):
    settings.LAB_AGENT_ENABLED = False
    settings.LAB_AGENT_WRITE_ENABLED = True
    settings.LAB_AGENT_WRITE_HTTP_ENABLED = True
    make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    res = client.get(
        "/api/ai/chat/t1/state",
        headers={"Authorization": f"Bearer {token}"},
    )
    body = res.json()
    assert body["code"] == 409
    assert (body.get("data") or {}).get("reason_code") == "AGENT_DISABLED"
    _flags_off()


def test_state_write_http_off_409(db, monkeypatch):
    settings.LAB_AGENT_ENABLED = True
    settings.LAB_AGENT_WRITE_ENABLED = True
    settings.LAB_AGENT_WRITE_HTTP_ENABLED = False
    make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    res = client.get(
        "/api/ai/chat/t1/state",
        headers={"Authorization": f"Bearer {token}"},
    )
    body = res.json()
    assert body["code"] == 409
    _flags_off()


def test_state_checkpointer_unavailable_503(db, monkeypatch):
    from harness_engineering.api_view.checkpointer import CheckpointUnavailable

    _flags_on(monkeypatch)
    make_student(db)
    client = TestClient(build_app(db))
    token = login(client)

    import harness_engineering.api_view.interrupts as interrupts_mod

    async def boom(key):
        raise CheckpointUnavailable("down")

    monkeypatch.setattr(interrupts_mod, "load_pending_interrupt", boom)
    res = client.get(
        "/api/ai/chat/t1/state",
        headers={"Authorization": f"Bearer {token}"},
    )
    body = res.json()
    assert body["code"] == 503
    _flags_off()


def test_state_invalid_thread_422(db, monkeypatch):
    _flags_on(monkeypatch)
    make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    res = client.get(
        "/api/ai/chat/a%20b/state",
        headers={"Authorization": f"Bearer {token}"},
    )
    body = res.json()
    assert body["code"] == 422
    _flags_off()


def test_state_none(db, monkeypatch):
    _flags_on(monkeypatch)
    make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    patch_pending(monkeypatch, {})
    res = client.get(
        "/api/ai/chat/t1/state",
        headers={"Authorization": f"Bearer {token}"},
    )
    data = res.json()["data"]
    assert data["interrupted"] is False
    assert data["expired"] is False
    assert data["allowed_decisions"] == []
    _flags_off()


def test_state_pending(db, monkeypatch):
    _flags_on(monkeypatch)
    user = make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    key = f"{user.id}:t1"
    pending = make_pending()
    patch_pending(monkeypatch, {key: pending})
    res = client.get(
        "/api/ai/chat/t1/state",
        headers={"Authorization": f"Bearer {token}"},
    )
    data = res.json()["data"]
    assert data["interrupted"] is True
    assert data["interrupt_type"] == "reservation_create"
    assert "化学实验室" in data["summary"]
    assert set(data["allowed_decisions"]) == {"approve", "reject"}
    assert data["expires_at"]
    _flags_off()


def test_state_expired(db, monkeypatch):
    _flags_on(monkeypatch)
    user = make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    key = f"{user.id}:t1"
    patch_pending(
        monkeypatch,
        {
            key: make_pending(
                created_at=datetime.now(timezone.utc) - timedelta(days=1),
                summary="SECRET_SUMMARY",
            )
        },
    )
    res = client.get(
        "/api/ai/chat/t1/state",
        headers={"Authorization": f"Bearer {token}"},
    )
    data = res.json()["data"]
    assert data["interrupted"] is False
    assert data["expired"] is True
    assert data.get("summary", "") == ""
    assert "SECRET_SUMMARY" not in json.dumps(data, ensure_ascii=False)
    _flags_off()


def test_state_does_not_build_agent(db, monkeypatch):
    _flags_on(monkeypatch)
    make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    patch_pending(monkeypatch, {})

    class BoomLoader:
        async def get(self, ctx, token):
            raise RuntimeError("should not build")

        def invalidate(self, ctx, token):
            return None

    patch_loader(monkeypatch, BoomLoader())
    res = client.get(
        "/api/ai/chat/t1/state",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert res.json()["data"]["interrupted"] is False
    _flags_off()


def test_state_no_internal_fields(db, monkeypatch):
    _flags_on(monkeypatch)
    user = make_student(db)
    client = TestClient(build_app(db))
    token = login(client)
    key = f"{user.id}:t1"
    patch_pending(monkeypatch, {key: make_pending()})
    res = client.get(
        "/api/ai/chat/t1/state",
        headers={"Authorization": f"Bearer {token}"},
    )
    blob = json.dumps(res.json(), ensure_ascii=False)
    for key_name in ("checkpoint_key", "user_id", "interrupt_id", "description"):
        assert key_name not in blob
    _flags_off()
