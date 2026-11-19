"""实验室查询工具：投影、日期校验、周作息。"""

from __future__ import annotations

import asyncio
import inspect
import json

import pytest
from fastmcp.exceptions import ToolError

from harness_engineering.mcp_server.tools import lab_query_tools


class _FakeRequest:
    def __init__(self):
        self.headers = {"authorization": "Bearer tok"}


class _FakeRequestContext:
    def __init__(self, request):
        self.request = request


class _FakeContext:
    def __init__(self):
        self.request_context = _FakeRequestContext(_FakeRequest())


def _run(coro):
    return asyncio.run(coro)


def test_signatures_have_no_identity_fields():
    for fn in (
        lab_query_tools.lab_get_detail,
        lab_query_tools.lab_get_open_status,
        lab_query_tools.lab_get_weekly_schedule,
    ):
        params = inspect.signature(fn).parameters
        assert {"user_id", "username", "owner_id", "role"}.isdisjoint(params)


def test_detail_projects_and_truncates(monkeypatch):
    async def fake_api_get(path, params=None, *, auth):
        assert path == "/api/lab/3"
        return {
            "id": 3,
            "name": "化学实验室",
            "description": "化" * 250,
            "img": "/uploads/a.png",
            "location": "301",
            "capacity": 20,
            "open_time": "08:00",
            "close_time": "17:00",
            "status": 1,
            "type": "exclusive",
            "is_open_today": True,
            "open_time_today": "08:00",
            "close_time_today": "17:00",
            "closure_reason_today": None,
        }

    monkeypatch.setattr(lab_query_tools, "api_get", fake_api_get)
    payload = json.loads(_run(lab_query_tools.lab_get_detail(_FakeContext(), 3)))
    assert payload["name"] == "化学实验室"
    assert len(payload["description"]) == 200
    assert "img" not in payload


def test_open_status_rejects_bad_date(monkeypatch):
    async def fake_api_get(*args, **kwargs):
        raise AssertionError("should not call upstream")

    monkeypatch.setattr(lab_query_tools, "api_get", fake_api_get)
    with pytest.raises(ToolError) as exc:
        _run(lab_query_tools.lab_get_open_status(_FakeContext(), 1, "2026/11/19"))
    assert "INVALID_ARGUMENT" in str(exc.value)


def test_weekly_schedule_two_calls_and_bool(monkeypatch):
    calls = []

    async def fake_api_get(path, params=None, *, auth):
        calls.append(path)
        if path.endswith("/schedule"):
            return [
                {"weekday": 7, "is_open": 0, "open_time": None, "close_time": None},
                {"weekday": 1, "is_open": 1, "open_time": "08:30", "close_time": "18:00"},
            ]
        return {"id": 1, "name": "化学实验室"}

    monkeypatch.setattr(lab_query_tools, "api_get", fake_api_get)
    payload = json.loads(_run(lab_query_tools.lab_get_weekly_schedule(_FakeContext(), 1)))
    assert calls == ["/api/lab/1", "/api/lab/1/schedule"]
    assert payload["lab_name"] == "化学实验室"
    assert payload["days"][0]["weekday_text"] == "周一"
    assert payload["days"][0]["is_open"] is True
    assert payload["days"][1]["is_open"] is False
