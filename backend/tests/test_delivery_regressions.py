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


def test_knowledge_base_docs_are_consistent():
    directory = Path(__file__).resolve().parents[1] / "data" / "kb"
    docs = {path.name: path.read_text(encoding="utf-8") for path in directory.glob("*.md")}

    assert len(docs) == 9
    # 一期已废弃「设备单与实验室单互不占用」，知识库不能保留旧说法
    assert all("互不占用" not in text for text in docs.values())

    assert "约了设备的申请，人数同样占用座位" in docs["预约资格与规则.md"]
    assert "只有「待审核」的预约可以由本人取消" in docs["取消与闭馆.md"]
    assert "开始时间 + 15 分钟" in docs["签到与签退.md"]
    assert "累计达到 2 次" in docs["爽约与限制.md"]
    assert "通过日期 ≤ 预约日期 ≤ 失效日期" in docs["培训规则.md"]
    # 开放时间以实时配置为准，知识库不再硬编码具体实验室时段
    assert "本文不列具体时间表" in docs["开放时间与作息.md"]
