"""预约只读工具。"""

from __future__ import annotations

import asyncio
import inspect
import json

import pytest
from fastmcp.exceptions import ToolError

from harness_engineering.mcp_server.tools import reservation_read_tools


class _FakeContext:
    def __init__(self):
        self.request_context = type(
            "Ctx",
            (),
            {"request": type("Req", (), {"headers": {"authorization": "Bearer tok"}})()},
        )()


def _run(coro):
    return asyncio.run(coro)


def test_signatures_have_no_identity_fields():
    for fn in (
        reservation_read_tools.reservation_check_availability,
        reservation_read_tools.reservation_list_mine,
        reservation_read_tools.reservation_no_show_status,
    ):
        params = inspect.signature(fn).parameters
        assert {"user_id", "username", "owner_id", "role"}.isdisjoint(params)


def test_availability_rejects_bad_time(monkeypatch):
    async def fake_api_get(*args, **kwargs):
        raise AssertionError("should not call")

    monkeypatch.setattr(reservation_read_tools, "api_get", fake_api_get)
    with pytest.raises(ToolError) as exc:
        _run(
            reservation_read_tools.reservation_check_availability(
                _FakeContext(),
                date="2026-11-19",
                start_time="16:00",
                end_time="14:00",
            )
        )
    assert "INVALID_ARGUMENT" in str(exc.value)


def test_availability_echoes_request(monkeypatch):
    async def fake_api_get(path, params=None, *, auth):
        return {"total": 0, "list": []}

    monkeypatch.setattr(reservation_read_tools, "api_get", fake_api_get)
    payload = json.loads(
        _run(
            reservation_read_tools.reservation_check_availability(
                _FakeContext(),
                date="2026-11-19",
                start_time="14:00",
                end_time="16:00",
                people_count=4,
            )
        )
    )
    assert payload["date"] == "2026-11-19"
    assert payload["people_count"] == 4
    assert payload["items"] == []


def test_upcoming_uses_summary_and_drops_identity(monkeypatch):
    captured = {}

    async def fake_api_get(path, params=None, *, auth):
        captured["path"] = path
        return {
            "total": 1,
            "by_status": [{"status": 1, "status_text": "已通过", "count": 1}],
            "upcoming": [
                {
                    "id": 8,
                    "user_id": 3,
                    "user_name": "甲",
                    "lab_id": 1,
                    "lab_name": "化学实验室",
                    "date": "2026-11-19",
                    "start_time": "14:00",
                    "end_time": "16:00",
                    "purpose": "research",
                    "people_count": 2,
                    "status": 1,
                    "status_text": "已通过",
                    "next_action": "签到",
                    "reason": None,
                    "remark": "内部备注",
                    "items": [
                        {
                            "equipment_id": 11,
                            "equipment_name": "离心机",
                            "quantity": 1,
                        }
                    ],
                }
            ],
        }

    monkeypatch.setattr(reservation_read_tools, "api_get", fake_api_get)
    payload = json.loads(
        _run(
            reservation_read_tools.reservation_list_mine(
                _FakeContext(),
                scope="upcoming",
                status=7,
            )
        )
    )
    assert captured["path"] == "/api/reservation/mine-summary"
    item = payload["items"][0]
    assert item["status_text"] == "已通过"
    assert "user_id" not in item
    assert "remark" not in item
    assert item["items"][0]["equipment_name"] == "离心机"


def test_all_scope_uses_mine_route(monkeypatch):
    captured = {}

    async def fake_api_get(path, params=None, *, auth):
        captured["path"] = path
        captured["params"] = params
        return {"total": 0, "list": []}

    monkeypatch.setattr(reservation_read_tools, "api_get", fake_api_get)
    payload = json.loads(
        _run(reservation_read_tools.reservation_list_mine(_FakeContext(), scope="all", status=1))
    )
    assert captured["path"] == "/api/reservation/mine"
    assert "mine" not in captured["params"]
    assert captured["params"]["status"] == 1
    assert payload["scope"] == "all"


def test_invalid_scope(monkeypatch):
    async def fake_api_get(*args, **kwargs):
        raise AssertionError("should not call")

    monkeypatch.setattr(reservation_read_tools, "api_get", fake_api_get)
    with pytest.raises(ToolError) as exc:
        _run(reservation_read_tools.reservation_list_mine(_FakeContext(), scope="mine"))
    assert "INVALID_ARGUMENT" in str(exc.value)


def test_no_show_whitelist(monkeypatch):
    async def fake_api_get(path, params=None, *, auth):
        return {
            "count": 1,
            "limit": 2,
            "window_days": 90,
            "window_start": "2026-08-21",
            "blocked": 0,
            "remaining": 1,
            "user_id": 9,
        }

    monkeypatch.setattr(reservation_read_tools, "api_get", fake_api_get)
    payload = json.loads(_run(reservation_read_tools.reservation_no_show_status(_FakeContext())))
    assert payload["blocked"] is False
    assert "user_id" not in payload
    assert set(payload) == {
        "count",
        "limit",
        "window_days",
        "window_start",
        "blocked",
        "remaining",
    }
