"""training_tools 单元测试：签名、投影、路径、分页。"""

from __future__ import annotations

import asyncio
import inspect
import json

import pytest
from fastmcp.exceptions import ToolError

from harness_engineering.mcp_server.tools import training_tools


class _FakeRequest:
    def __init__(self, headers: dict[str, str] | None = None):
        # 注意：不要用 `headers or default`，空 dict 也是合法「无 Authorization」
        self.headers = (
            {"authorization": "Bearer tok-a"} if headers is None else headers
        )


class _FakeRequestContext:
    def __init__(self, request):
        self.request = request


class _FakeContext:
    def __init__(self, headers: dict[str, str] | None = None):
        self.request_context = _FakeRequestContext(_FakeRequest(headers))


def _run(coro):
    return asyncio.run(coro)


def test_signature_has_no_identity_fields():
    params = inspect.signature(training_tools.training_list_mine).parameters
    assert "user_id" not in params
    assert "owner_id" not in params
    assert "username" not in params
    assert "role" not in params
    assert set(params) == {"ctx", "page", "page_size"}


def test_calls_my_endpoint_and_projects(monkeypatch):
    captured = {}

    async def fake_api_get(path, params=None, *, auth):
        captured["path"] = path
        captured["params"] = params
        captured["auth"] = auth
        return {
            "total": 1,
            "list": [
                {
                    "id": 12,
                    "user_id": 99,
                    "user_name": "不该出现",
                    "equipment_id": 5,
                    "equipment_name": "高精度示波器",
                    "lab_id": 2,
                    "lab_name": "电子实验室",
                    "require_training": True,
                    "passed_at": "2026-03-01",
                    "expires_at": "2027-03-01",
                    "status": "valid",
                    "remark": "x" * 200,
                    "created_by": 1,
                    "creator_name": "管理员",
                }
            ],
        }

    monkeypatch.setattr(training_tools, "api_get", fake_api_get)
    raw = _run(
        training_tools.training_list_mine(
            _FakeContext(),
            page=0,
            page_size=999,
        )
    )
    payload = json.loads(raw)
    assert captured["path"] == "/api/training/my"
    assert captured["params"]["page"] == 1
    assert captured["params"]["page_size"] == 50
    assert captured["auth"] == "Bearer tok-a"
    assert payload["page"] == 1
    assert payload["page_size"] == 50
    assert payload["total"] == 1
    item = payload["items"][0]
    assert item["equipment_name"] == "高精度示波器"
    assert item["status"] == "valid"
    assert len(item["remark"]) == 120
    assert "user_id" not in item
    assert "user_name" not in item
    assert "created_by" not in item
    assert "creator_name" not in item


def test_empty_list_ok(monkeypatch):
    async def fake_api_get(path, params=None, *, auth):
        return {"total": 0, "list": []}

    monkeypatch.setattr(training_tools, "api_get", fake_api_get)
    payload = json.loads(_run(training_tools.training_list_mine(_FakeContext())))
    assert payload["total"] == 0
    assert payload["items"] == []


def test_missing_auth_raises():
    with pytest.raises(ToolError) as exc:
        _run(training_tools.training_list_mine(_FakeContext(headers={})))
    assert "AUTH_REQUIRED" in str(exc.value)


def test_tool_error_propagates(monkeypatch):
    async def boom(path, params=None, *, auth):
        raise ToolError(
            json.dumps(
                {"error_code": "AUTH_EXPIRED", "message": "过期"},
                ensure_ascii=False,
            )
        )

    monkeypatch.setattr(training_tools, "api_get", boom)
    with pytest.raises(ToolError) as exc:
        _run(training_tools.training_list_mine(_FakeContext()))
    assert "AUTH_EXPIRED" in str(exc.value)
