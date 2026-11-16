"""一期保留的旧回归：登录凭证、知识库条文。

AI 对话轮次相关用例随旧 ai_service / agent 移除；重建 Harness Agent 后再补。
在 backend 目录执行 python -m pytest tests -v。
使用内存 SQLite，不读取 .env、不连接外部数据库或模型服务。
"""
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.dependencies.auth import get_current_user, oauth2_scheme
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


def test_knowledge_matches_reservation_rules():
    directory = Path(__file__).resolve().parents[1] / "data" / "kb"
    booking = (directory / "预约规则.md").read_text(encoding="utf-8")
    equipment = (directory / "设备使用.md").read_text(encoding="utf-8")
    assert "本人只能取消待审核" in booking
    assert "分别判断时段冲突，互不占用" in equipment
    assert len(list(directory.glob("*.md"))) == 4
