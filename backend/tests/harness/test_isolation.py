"""A/B 隔离与私有工具负向断言（假 api_get，不连真实网络）。"""

from __future__ import annotations

import asyncio
import inspect
import json

import pytest
from fastmcp.exceptions import ToolError
from pydantic import TypeAdapter, ValidationError

from harness_engineering.mcp_server.http_base import AUTH_REQUIRED
from harness_engineering.mcp_server.tools import kb_tools, reservation_read_tools, training_tools
from harness_engineering.mcp_server.tools.reservation_read_tools import (
    reservation_list_mine,
    reservation_no_show_status,
)
from harness_engineering.mcp_server.tools.kb_tools import search_lab_docs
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


def _reservation(rid: int, lab_name: str) -> dict:
    return {
        "id": rid,
        "user_id": 999,
        "user_name": "泄露",
        "voided_by": 1,
        "lab_id": 1,
        "lab_name": lab_name,
        "date": "2026-11-20",
        "start_time": "10:00",
        "end_time": "11:00",
        "purpose": "personal",
        "people_count": 1,
        "status": 1,
        "status_text": "已通过",
        "next_action": "到场签到",
        "reason": None,
        "items": [],
    }


def _summary(rid: int, lab_name: str) -> dict:
    return {
        "total": 1,
        "by_status": [{"status": 1, "status_text": "已通过", "count": 1}],
        "upcoming": [_reservation(rid, lab_name)],
    }


def test_ab_reservation_and_no_show_isolated(monkeypatch):
    """预约和爽约跟培训一样，只跟着 Authorization 走，A/B 不交叉。"""

    async def fake_api_get(path, params=None, *, auth):
        if path == "/api/reservation/mine-summary":
            return _summary(101, "甲实验室") if auth == "Bearer tok-a" else _summary(201, "乙实验室")
        if path == "/api/reservation/mine":
            rid = 101 if auth == "Bearer tok-a" else 201
            lab = "甲实验室" if auth == "Bearer tok-a" else "乙实验室"
            return {"total": 1, "list": [_reservation(rid, lab)]}
        if path == "/api/reservation/no-show-status":
            count = 1 if auth == "Bearer tok-a" else 0
            return {
                "count": count,
                "limit": 2,
                "window_days": 90,
                "window_start": "2026-08-21",
                "blocked": False,
                "remaining": 2 - count,
            }
        raise AssertionError(path)

    monkeypatch.setattr(reservation_read_tools, "api_get", fake_api_get)

    async def once(auth: str) -> tuple[set[int], set[int], int, str]:
        upcoming = json.loads(
            await reservation_list_mine(_FakeContext(auth), scope="upcoming")
        )
        history = json.loads(
            await reservation_list_mine(_FakeContext(auth), scope="all")
        )
        no_show = json.loads(await reservation_no_show_status(_FakeContext(auth)))
        upcoming_ids = {item["id"] for item in upcoming["items"]}
        history_ids = {item["id"] for item in history["items"]}
        blob = json.dumps(
            {"upcoming": upcoming, "history": history, "no_show": no_show},
            ensure_ascii=False,
        )
        return upcoming_ids, history_ids, int(no_show["count"]), blob

    async def run():
        results = await asyncio.gather(
            *[once("Bearer tok-a") for _ in range(5)],
            *[once("Bearer tok-b") for _ in range(5)],
        )
        a_rows, b_rows = results[:5], results[5:]
        assert all(row[0] == {101} and row[1] == {101} and row[2] == 1 for row in a_rows)
        assert all(row[0] == {201} and row[1] == {201} and row[2] == 0 for row in b_rows)
        for a in a_rows:
            for b in b_rows:
                assert a[0].isdisjoint(b[0])
                assert a[1].isdisjoint(b[1])
                assert "乙实验室" not in a[3]
                assert "甲实验室" not in b[3]
                assert "user_id" not in a[3]
                assert "user_name" not in a[3]
                assert "voided_by" not in a[3]

    _run(run())


def test_reservation_tools_reject_user_id_in_schema():
    from pydantic import BaseModel, ConfigDict

    class ReservationListArgs(BaseModel):
        model_config = ConfigDict(extra="forbid")
        scope: str = "upcoming"
        status: int | None = None
        page: int = 1
        page_size: int = 20

    assert "user_id" not in inspect.signature(reservation_list_mine).parameters
    assert "user_id" not in inspect.signature(reservation_no_show_status).parameters
    with pytest.raises(ValidationError):
        TypeAdapter(ReservationListArgs).validate_python(
            {"scope": "all", "user_id": 2}
        )


def test_kb_is_public_and_has_no_identity(monkeypatch):
    """知识库对所有学生返回同一批公共文档，输出里没有身份字段。"""

    async def fake_api_post(path, json_body=None, *, auth):
        assert path == "/api/ai/kb/search"
        assert "user_id" not in (json_body or {})
        return {
            "query": json_body["query"],
            "has_candidates": True,
            "hits": [
                {
                    "source": "爽约与限制.md",
                    "score": 0.8,
                    "content": "近 90 天未核销爽约达到 2 次后暂时不能新预约。",
                    "user_id": 999,
                    "user_name": "泄露",
                }
            ],
        }

    monkeypatch.setattr(kb_tools, "api_post", fake_api_post)
    assert "user_id" not in inspect.signature(search_lab_docs).parameters

    async def once(auth: str) -> str:
        return await search_lab_docs(_FakeContext(auth), "爽约几次不能预约")

    a = json.loads(_run(once("Bearer tok-a")))
    b = json.loads(_run(once("Bearer tok-b")))
    assert a == b
    blob = json.dumps(a, ensure_ascii=False)
    assert "user_id" not in blob
    assert "user_name" not in blob
    assert a["hits"][0]["source"] == "爽约与限制.md"