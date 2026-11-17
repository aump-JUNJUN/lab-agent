"""lab_tools 单元测试：字段投影、参数校验、翻页拆分。"""

from __future__ import annotations

import asyncio
import inspect
import json

import pytest
from fastmcp.exceptions import ToolError

from harness_engineering.mcp_server.tools import lab_tools


class _FakeRequest:
    def __init__(self, headers: dict[str, str] | None = None):
        self.headers = headers or {"authorization": "Bearer tok"}


class _FakeRequestContext:
    def __init__(self, request):
        self.request = request


class _FakeContext:
    def __init__(self):
        self.request_context = _FakeRequestContext(_FakeRequest())


def _run(coro):
    return asyncio.run(coro)


def test_signatures_have_no_user_id():
    for fn in (lab_tools.lab_list, lab_tools.lab_get_today):
        params = inspect.signature(fn).parameters
        assert "user_id" not in params
        assert "owner_id" not in params


def test_lab_list_projection_and_clamp(monkeypatch):
    captured = {}

    async def fake_api_get(path, params=None, *, auth):
        captured["path"] = path
        captured["params"] = params
        captured["auth"] = auth
        return {
            "total": 1,
            "list": [
                {
                    "id": 1,
                    "name": "电子实验室",
                    "description": "x" * 200,
                    "img": "http://img",
                    "location": "A201",
                    "capacity": 20,
                    "open_time": "08:00",
                    "close_time": "18:00",
                    "type": "shared",
                    "status": 1,
                    "is_open_today": True,
                    "open_time_today": "08:00",
                    "close_time_today": "18:00",
                    "closure_reason_today": None,
                }
            ],
        }

    monkeypatch.setattr(lab_tools, "api_get", fake_api_get)
    raw = _run(
        lab_tools.lab_list(
            _FakeContext(),
            keywords="  电子  ",
            status=1,
            page=0,
            page_size=999,
        )
    )
    payload = json.loads(raw)
    assert captured["path"] == "/api/lab/list"
    assert captured["params"]["page"] == 1
    assert captured["params"]["page_size"] == 50
    assert captured["params"]["keywords"] == "电子"
    assert payload["page"] == 1
    assert payload["page_size"] == 50
    item = payload["items"][0]
    assert item["name"] == "电子实验室"
    assert "img" not in item
    assert "open_time" not in item
    assert len(item["description"]) == 120


def test_lab_list_rejects_status_zero():
    with pytest.raises(ToolError) as exc:
        _run(lab_tools.lab_list(_FakeContext(), status=0))
    assert "INVALID_STATUS" in str(exc.value)


def test_lab_get_today_split_and_pagination(monkeypatch):
    calls = []

    async def fake_api_get(path, params=None, *, auth):
        calls.append(params)
        page = params["page"]
        # total 超过 10*100，逼出 truncated=true
        total = 1500
        if page == 1:
            return {
                "total": total,
                "list": [
                    {
                        "id": 1,
                        "name": "开着的",
                        "location": "A",
                        "capacity": 10,
                        "type": "shared",
                        "is_open_today": True,
                        "open_time_today": "08:00",
                        "close_time_today": "18:00",
                        "closure_reason_today": None,
                    },
                    {
                        "id": 2,
                        "name": "关着的",
                        "location": "B",
                        "capacity": 10,
                        "type": "shared",
                        "is_open_today": False,
                        "open_time_today": None,
                        "close_time_today": None,
                        "closure_reason_today": None,
                    },
                ],
            }
        if page == 2:
            return {
                "total": total,
                "list": [
                    {
                        "id": 3,
                        "name": "维护",
                        "location": "C",
                        "capacity": 5,
                        "type": "shared",
                        "is_open_today": False,
                        "closure_reason_today": "设备维护",
                    }
                ],
            }
        return {"total": total, "list": []}

    monkeypatch.setattr(lab_tools, "api_get", fake_api_get)
    payload = json.loads(_run(lab_tools.lab_get_today(_FakeContext())))
    assert len(calls) == 10
    assert payload["open_count"] == 1
    assert payload["closed_count"] == 2
    assert payload["open_labs"][0]["name"] == "开着的"
    assert payload["closed_labs"][0]["closure_reason_today"] == "今日不开放"
    assert payload["closed_labs"][1]["closure_reason_today"] == "设备维护"
    assert payload["truncated"] is True


def test_lab_get_today_fails_whole_when_page_fails(monkeypatch):
    async def fake_api_get(path, params=None, *, auth):
        if params["page"] == 1:
            return {
                "total": 200,
                "list": [
                    {
                        "id": 1,
                        "name": "A",
                        "is_open_today": True,
                        "location": "x",
                        "capacity": 1,
                        "type": "shared",
                    }
                ],
            }
        raise ToolError("boom")

    monkeypatch.setattr(lab_tools, "api_get", fake_api_get)
    with pytest.raises(ToolError):
        _run(lab_tools.lab_get_today(_FakeContext()))
