"""一期保留的旧回归：登录凭证、AI 对话轮次、知识库条文。

在 backend 目录执行 python -m pytest tests -v。
使用内存 SQLite 与模拟模型响应，不读取 .env、不连接外部数据库或模型服务。
"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from app.common.exceptions import BusinessException
from app.dependencies.auth import get_current_user, oauth2_scheme
from app.schemas.ai import ChatMessage, ChatRequest
from app.services import ai_service
from app.utils.jwt import create_access_token


def test_deleted_user_with_valid_token_gets_401(db, student):
    token = create_access_token(student.id)
    db.delete(student)
    db.commit()
    with pytest.raises(HTTPException) as error:
        get_current_user(token, db)
    assert error.value.status_code == 401


def test_login_documentation_url():
    assert oauth2_scheme.model.flows.password.tokenUrl == "/api/auth/login"


def run_chat(db, final_content="answer", final_error=None, tool_rounds=3):
    calls = []
    tool = SimpleNamespace(
        id="call-1", function=SimpleNamespace(name="list_open_labs", arguments="{}")
    )

    def create(**kwargs):
        calls.append(kwargs)
        final = len(calls) > tool_rounds
        if final and final_error:
            raise final_error
        message = SimpleNamespace(
            tool_calls=[] if final else [tool],
            content=final_content if final else None,
        )
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    request = ChatRequest(messages=[ChatMessage(role="user", content="list labs")])
    with (
        patch.object(ai_service, "get_client", return_value=client),
        patch.object(ai_service, "run_tool", return_value="{}") as run_tool,
        patch.object(ai_service.traceback, "print_exc"),
    ):
        if final_error or not final_content.strip():
            with pytest.raises(BusinessException):
                ai_service.chat(db, request)
        else:
            content = ai_service.chat(db, request)
            assert ChatMessage(role="assistant", content=content).content == final_content
        assert run_tool.call_count == tool_rounds
    assert len(calls) == tool_rounds + 1
    if tool_rounds == 3:
        assert calls[-1]["tool_choice"] == "none"
        assert [message["role"] for message in calls[-1]["messages"][-6:]] == [
            "assistant",
            "tool",
        ] * 3


def test_three_tool_rounds_produce_final_answer(db):
    run_chat(db)


def test_normal_answer_returns_without_extra_call(db):
    run_chat(db, tool_rounds=0)


def test_empty_final_answer_is_reported(db):
    run_chat(db, final_content=" ")


def test_final_model_failure_is_reported(db):
    run_chat(db, final_error=RuntimeError("simulated model failure"))


def test_knowledge_matches_reservation_rules():
    directory = Path(__file__).resolve().parents[1] / "data" / "kb"
    booking = (directory / "预约规则.md").read_text(encoding="utf-8")
    equipment = (directory / "设备使用.md").read_text(encoding="utf-8")
    assert "本人只能取消待审核" in booking
    assert "分别判断时段冲突，互不占用" in equipment
    assert len(list(directory.glob("*.md"))) == 4
