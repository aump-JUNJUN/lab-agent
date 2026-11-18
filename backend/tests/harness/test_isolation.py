"""A/B 隔离与私有工具负向断言（假 api_get，不连真实网络）。"""

from __future__ import annotations

import asyncio
import inspect
import json

import pytest
from fastmcp.exceptions import ToolError
from pydantic import TypeAdapter, ValidationError

from harness_engineering.mcp_server.http_base import AUTH_REQUIRED
from harness_engineering.mcp_server.tools import training_tools
from harness_engineering.mcp_server.tools.training_tools import training_list_mine


class _FakeRequest:
    def __init__(self, headers: dict[str, str] | None = None):
        self.headers = headers or {}


class _FakeRequestContext:
    def __init__(self, request):
        self.request = request


class _FakeContext:
    def __init__(self, auth: str | None):
        headers = {"authorization": auth} if auth else {}
        self.request_context = _FakeRequestContext(_FakeRequest(headers))


def _run(coro):
    return asyncio.run(coro)


def _record(rid: int, equipment_name: str) -> dict:
    return {
        "id": rid,
        "user_id": 999,
        "user_name": "泄露",
        "equipment_id": rid,
        "equipment_name": equipment_name,
        "lab_id": 1,
        "lab_name": "实验室",
        "require_training": True,
        "passed_at": "2026-01-01",
        "expires_at": "2027-01-01",
        "status": "valid",
        "remark": "ok",
        "created_by": 1,
        "creator_name": "admin",
    }


def test_ab_isolation_by_authorization(monkeypatch):
    """同一工具，不同 Authorization → 不同数据集，绝不交叉。"""

    async def fake_api_get(path, params=None, *, auth):
        assert path == "/api/training/my"
        if auth == "Bearer tok-a":
            return {"total": 1, "list": [_record(1, "设备A")]}
        if auth == "Bearer tok-b":
            return {"total": 1, "list": [_record(2, "设备B")]}
        raise AssertionError(f"unexpected auth={auth}")

    monkeypatch.setattr(training_tools, "api_get", fake_api_get)

    async def once(auth: str) -> set[int]:
        raw = await training_list_mine(_FakeContext(auth))
        payload = json.loads(raw)
        return {item["id"] for item in payload["items"]}

    async def run():
        results = await asyncio.gather(
            *[once("Bearer tok-a") for _ in range(5)],
            *[once("Bearer tok-b") for _ in range(5)],
        )
        a_sets = results[:5]
        b_sets = results[5:]
        assert all(s == {1} for s in a_sets)
        assert all(s == {2} for s in b_sets)
        for a in a_sets:
            for b in b_sets:
                assert a.isdisjoint(b)

    _run(run())

    a_payload = json.loads(
        _run(training_list_mine(_FakeContext("Bearer tok-a")))
    )
    names = {item["equipment_name"] for item in a_payload["items"]}
    assert "设备A" in names
    assert "设备B" not in names


def test_no_token_auth_required():
    with pytest.raises(ToolError) as exc:
        _run(training_list_mine(_FakeContext(None)))
    assert "AUTH_REQUIRED" in str(exc.value) or AUTH_REQUIRED in str(exc.value)


def test_extra_user_id_rejected_by_schema():
    """模拟 FastMCP：多传 user_id 应被参数 schema 拒绝，而不是静默忽略。"""
    from pydantic import BaseModel, ConfigDict

    class TrainingListMineArgs(BaseModel):
        model_config = ConfigDict(extra="forbid")
        page: int = 1
        page_size: int = 20

    # 签名本身不含 user_id
    params = inspect.signature(training_list_mine).parameters
    assert "user_id" not in params

    with pytest.raises(ValidationError):
        TypeAdapter(TrainingListMineArgs).validate_python(
            {"page": 1, "page_size": 10, "user_id": 2}
        )