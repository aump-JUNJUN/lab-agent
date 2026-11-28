"""L0.5/L0.7 负向护栏：无写工具、无 checkpointer、无 chat 表、thread_id 只回显。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from langchain_core.tools import StructuredTool

from app.database import Base
from harness_engineering.agent import main_agent
from harness_engineering.agent.main_agent import (
    ALLOWED_READ_TOOLS,
    DEFERRED_READ_TOOLS,
    KNOWN_MCP_TOOLS,
    PRIVATE_READ_TOOLS,
    PUBLIC_READ_TOOLS,
    WRITE_TOOLS,
)
from harness_engineering.agent.schema import LabContext


def _run(coro):
    return asyncio.run(coro)


def _tool(name: str):
    return StructuredTool.from_function(
        func=lambda: name,
        name=name,
        description=name,
    )


def _student() -> LabContext:
    return LabContext(
        user_id=1,
        username="student1",
        name="同学甲",
        role="student",
        today="2026-11-19",
    )


def test_allowed_tools_are_read_only():
    """白名单只有只读工具，不含预约/签到/取消等写操作名。"""
    write_like = {
        "reservation_create",
        "reservation_cancel",
        "reservation_update",
        "check_in",
        "sign_in",
        "write_file",
        "shell",
    }
    assert ALLOWED_READ_TOOLS == PUBLIC_READ_TOOLS | PRIVATE_READ_TOOLS
    assert len(ALLOWED_READ_TOOLS) == 11
    assert len(KNOWN_MCP_TOOLS) == 15
    assert DEFERRED_READ_TOOLS == set()
    assert WRITE_TOOLS == {
        "reservation_create",
        "reservation_cancel",
        "reservation_check_in",
        "reservation_check_out",
    }
    assert KNOWN_MCP_TOOLS - ALLOWED_READ_TOOLS == WRITE_TOOLS
    assert not (ALLOWED_READ_TOOLS & write_like)
    assert ALLOWED_READ_TOOLS.isdisjoint(WRITE_TOOLS)


def test_create_main_agent_checkpointer_none(monkeypatch):
    """L1.3 阶段仍然 checkpointer=None，不恢复历史。"""

    async def ok(_token):
        return [
            _tool("lab_list"),
            _tool("lab_get_today"),
            _tool("lab_get_detail"),
            _tool("lab_get_open_status"),
            _tool("lab_get_weekly_schedule"),
            _tool("equipment_list"),
            _tool("reservation_check_availability"),
            _tool("search_lab_docs"),
            _tool("training_list_mine"),
            _tool("reservation_list_mine"),
            _tool("reservation_no_show_status"),
        ]

    captured = {}

    def fake_create(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(ainvoke=None, nodes={})

    monkeypatch.setattr(main_agent, "load_mcp_tools", ok)
    monkeypatch.setattr(main_agent, "create_deep_agent", fake_create)
    monkeypatch.setattr(main_agent, "configure_deepagents", lambda: None)
    monkeypatch.setattr(
        main_agent,
        "get_llm",
        lambda: SimpleNamespace(model_name="mock"),
    )

    _run(main_agent.create_main_agent(_student(), "tok"))
    assert captured.get("checkpointer") is None
    assert captured.get("tools") == []


def test_no_chat_history_table():
    """模型层没有对话历史表（L0 不持久化聊天）。"""
    names = set(Base.metadata.tables)
    forbidden = {
        "chat_messages",
        "chat_sessions",
        "agent_threads",
        "conversation_messages",
        "ai_messages",
    }
    assert not (names & forbidden)


def test_thread_id_echo_only_no_history_restore(db, monkeypatch):
    """客户端 thread_id 只回显到 done；本轮输入不因 thread_id 加载历史。"""
    import json

    from fastapi import FastAPI, HTTPException
    from fastapi.exceptions import RequestValidationError
    from fastapi.testclient import TestClient
    from langchain_core.messages import AIMessage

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
    import harness_engineering.api_view as api_view_mod

    user = User(
        username="guard_student",
        password=hash_password("123456"),
        name="护栏同学",
        role="student",
        status=1,
    )
    db.add(user)
    db.commit()

    app = FastAPI()
    app.include_router(api)
    app.add_exception_handler(BusinessException, bussiness_excpetion_hadler)
    app.add_exception_handler(HTTPException, http_excpetion_hadler)
    app.add_exception_handler(RequestValidationError, validation_excpetion_hadler)
    app.add_exception_handler(Exception, global_excpetion_hadler)

    def override_get_db():
        try:
            yield db
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    settings.LAB_AGENT_ENABLED = True

    class FakeAgent:
        async def astream(self, inputs, **kwargs):
            # 关闭存档时只应看到请求体里的 messages，没有历史恢复注入。
            msgs = inputs.get("messages") or []
            assert len(msgs) == 1
            assert getattr(msgs[0], "content", None) == "本轮问题"
            # 关存档时不注入 thread，追踪 metadata 可以单独出现。
            cfg = kwargs.get("config") or {}
            assert "configurable" not in cfg
            yield (
                (),
                "messages",
                (
                    AIMessage(content="ok"),
                    {"langgraph_checkpoint_ns": "", "langgraph_node": "model"},
                ),
            )

    class FakeLoader:
        async def get(self, ctx, token):
            return FakeAgent()

        def invalidate(self, ctx, token):
            return None

    monkeypatch.setattr(api_view_mod, "get_agent_loader", lambda: FakeLoader())

    client = TestClient(app)
    login = client.post(
        "/api/auth/login",
        json={"username": "guard_student", "password": "123456"},
    )
    token = login.json()["data"]["token"]
    with client.stream(
        "POST",
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "messages": [{"role": "user", "content": "本轮问题"}],
            "thread_id": "client-supplied-tid-xyz",
        },
    ) as res:
        assert res.status_code == 200
        body = "".join(res.iter_text())

    events = []
    for block in body.split("\n\n"):
        for line in block.split("\n"):
            if line.startswith("data:"):
                events.append(json.loads(line[5:].strip()))
    done = [e for e in events if e.get("type") == "done"]
    assert done
    assert done[-1].get("thread_id") == "client-supplied-tid-xyz"
    settings.LAB_AGENT_ENABLED = False
