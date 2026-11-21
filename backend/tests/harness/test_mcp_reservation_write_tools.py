"""预约写工具：一次 HTTP、确定性幂等键、结果投影。不连真实后端。"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastmcp.exceptions import ToolError

from app.schemas.reservation import ReservationCreateRequest
from app.services.idempotency_service import (
    canonical_create_payload as backend_canonical,
)
from app.services.reservation_status import STATUS_NEXT_ACTION, STATUS_TEXT
from harness_engineering.agent.main_agent import (
    ALLOWED_READ_TOOLS,
    KNOWN_MCP_TOOLS,
    WRITE_TOOLS,
)
from harness_engineering.mcp_server import http_base
from harness_engineering.mcp_server.tools._common import (
    WRITE_POST_STATE,
    build_idempotency_key,
    canonical_create_payload,
)
from harness_engineering.mcp_server.tools.reservation_write_tools import (
    ReservationItemArg,
    reservation_cancel,
    reservation_check_in,
    reservation_check_out,
    reservation_create,
)


class _FakeRequest:
    def __init__(self, headers: dict[str, str] | None = None):
        self.headers = headers or {}


class _FakeRequestContext:
    def __init__(self, request):
        self.request = request


class _FakeContext:
    def __init__(self, headers: dict[str, str] | None = None):
        self.request_context = _FakeRequestContext(_FakeRequest(headers))


def _run(coro):
    return asyncio.run(coro)


def _ctx():
    return _FakeContext({"authorization": "Bearer tok"})


def _install(monkeypatch, handler):
    client = httpx.AsyncClient(
        base_url="http://test",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    monkeypatch.setattr(http_base, "_client", client)
    return client


CREATE_ARGS = dict(
    lab_id=3,
    date="2026-11-23",
    start_time="10:00",
    end_time="11:00",
    purpose="research",
    people_count=2,
    course="  嵌入式  ",
    remark="  带笔记本  ",
)


def test_canonical_matches_backend():
    tool_payload = canonical_create_payload(
        lab_id=3,
        date=" 2026-11-23 ",
        start_time="10:00",
        end_time="11:00",
        purpose="research",
        people_count=2,
        course="  嵌入式  ",
        remark=None,
        items=[
            {"equipment_id": 8, "quantity": 1},
            {"equipment_id": 2, "quantity": 3},
        ],
    )
    backend_payload = backend_canonical(
        ReservationCreateRequest(
            lab_id=3,
            date=" 2026-11-23 ",
            start_time="10:00",
            end_time="11:00",
            purpose="research",
            people_count=2,
            course="  嵌入式  ",
            remark=None,
            items=[
                {"equipment_id": 8, "quantity": 1},
                {"equipment_id": 2, "quantity": 3},
            ],
        )
    )
    assert tool_payload == backend_payload
    assert tool_payload["items"][0]["equipment_id"] == 2
    assert tool_payload["course"] == "嵌入式"
    assert tool_payload["remark"] == ""


def test_post_state_matches_reservation_status():
    for operation, (status, text, action) in WRITE_POST_STATE.items():
        assert STATUS_TEXT[status] == text
        assert STATUS_NEXT_ACTION[status] == action
        assert operation in WRITE_TOOLS


def test_known_tools_are_reads_plus_writes():
    assert WRITE_TOOLS == {
        "reservation_create",
        "reservation_cancel",
        "reservation_check_in",
        "reservation_check_out",
    }
    assert len(ALLOWED_READ_TOOLS) == 11
    assert KNOWN_MCP_TOOLS == ALLOWED_READ_TOOLS | WRITE_TOOLS
    assert ALLOWED_READ_TOOLS.isdisjoint(WRITE_TOOLS)


def test_create_sends_one_request_and_stable_key(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "code": 200,
                "message": "ok",
                "data": {"id": 41, "status": 0, "status_text": "待审核", "user_id": 9},
            },
        )

    client = _install(monkeypatch, handler)
    first = json.loads(
        _run(
            reservation_create(
                _ctx(),
                **CREATE_ARGS,
                items=[
                    ReservationItemArg(equipment_id=8, quantity=1),
                    ReservationItemArg(equipment_id=2, quantity=3),
                ],
            )
        )
    )
    second = json.loads(
        _run(
            reservation_create(
                _ctx(),
                **CREATE_ARGS,
                items=[
                    ReservationItemArg(equipment_id=2, quantity=3),
                    ReservationItemArg(equipment_id=8, quantity=1),
                ],
            )
        )
    )
    assert first == {"id": 41, "status": 0, "status_text": "待审核"}
    assert second == first
    assert len(seen) == 2
    assert seen[0].method == "POST"
    assert seen[0].url.path == "/api/reservation"
    assert seen[0].headers["idempotency-key"] == seen[1].headers["idempotency-key"]
    body = json.loads(seen[0].content)
    expected = canonical_create_payload(
        lab_id=3,
        date="2026-11-23",
        start_time="10:00",
        end_time="11:00",
        purpose="research",
        people_count=2,
        course="嵌入式",
        remark="带笔记本",
        items=[
            {"equipment_id": 8, "quantity": 1},
            {"equipment_id": 2, "quantity": 3},
        ],
    )
    assert body["course"] == "嵌入式"
    assert body["remark"] == "带笔记本"
    assert seen[0].headers["idempotency-key"] == build_idempotency_key("create", expected)
    assert "authorization" not in {key.lower() for key in body}
    _run(client.aclose())


def test_changed_people_count_changes_key(monkeypatch):
    keys = []

    def handler(request: httpx.Request) -> httpx.Response:
        keys.append(request.headers["idempotency-key"])
        return httpx.Response(
            200,
            json={
                "code": 200,
                "message": "ok",
                "data": {"id": 1, "status": 0, "status_text": "待审核"},
            },
        )

    client = _install(monkeypatch, handler)
    _run(reservation_create(_ctx(), **CREATE_ARGS))
    changed = dict(CREATE_ARGS)
    changed["people_count"] = 3
    _run(reservation_create(_ctx(), **changed))
    assert keys[0] != keys[1]
    _run(client.aclose())


def test_create_missing_identity_is_unknown(monkeypatch):
    client = _install(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            json={"code": 200, "message": "ok", "data": {"status": 0}},
        ),
    )
    with pytest.raises(ToolError) as exc:
        _run(reservation_create(_ctx(), **CREATE_ARGS))
    payload = json.loads(str(exc.value))
    assert payload["error_code"] == "WRITE_RESULT_UNKNOWN"
    assert "我的预约" in payload["message"]
    _run(client.aclose())


def test_create_business_exception_is_not_unknown(monkeypatch):
    client = _install(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            json={
                "code": 500,
                "message": "该时段已有预约",
                "data": {"reason_code": "TIME_CONFLICT"},
            },
        ),
    )
    with pytest.raises(ToolError) as exc:
        _run(reservation_create(_ctx(), **CREATE_ARGS))
    payload = json.loads(str(exc.value))
    assert payload["error_code"] == "BUSINESS_ERROR"
    assert payload["message"] == "该时段已有预约"
    assert payload["reason_code"] == "TIME_CONFLICT"
    _run(client.aclose())


def test_idempotency_codes_are_forwarded(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "code": 409,
                "message": "同一把钥匙不能换参数",
                "data": {"reason_code": "IDEMPOTENCY_KEY_REUSED"},
            },
        )

    client = _install(monkeypatch, handler)
    with pytest.raises(ToolError) as exc:
        _run(reservation_create(_ctx(), **CREATE_ARGS))
    assert json.loads(str(exc.value))["error_code"] == "IDEMPOTENCY_KEY_REUSED"
    _run(client.aclose())


def test_cancel_projects_cancelled(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"code": 200, "message": "ok", "data": None})

    client = _install(monkeypatch, handler)
    payload = json.loads(_run(reservation_cancel(_ctx(), 17)))
    assert payload == {
        "reservation_id": 17,
        "status": 3,
        "status_text": "已取消",
        "next_action": "无需到场；需要时重新预约",
    }
    assert seen[0].method == "PUT"
    assert seen[0].url.path == "/api/reservation/17/cancel"
    assert "idempotency-key" not in seen[0].headers
    assert seen[0].content in (b"", None)
    _run(client.aclose())


def test_check_in_projects_in_use(monkeypatch):
    client = _install(
        monkeypatch,
        lambda request: httpx.Response(200, json={"code": 200, "message": "ok", "data": None}),
    )
    payload = json.loads(_run(reservation_check_in(_ctx(), 18)))
    assert payload["status"] == 5
    assert payload["status_text"] == "使用中"
    _run(client.aclose())


def test_check_out_omits_empty_note(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"code": 200, "message": "ok", "data": None})

    client = _install(monkeypatch, handler)
    empty = json.loads(_run(reservation_check_out(_ctx(), 19, "   ")))
    noted = json.loads(_run(reservation_check_out(_ctx(), 19, "  用完了  ")))
    assert empty["status"] == 6
    assert noted["status_text"] == "已完成"
    assert seen[0].content in (b"", None)
    assert json.loads(seen[1].content) == {"usage_note": "用完了"}
    _run(client.aclose())


def test_timeout_is_unknown_and_not_retried(monkeypatch):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        raise httpx.TimeoutException("slow")

    client = _install(monkeypatch, handler)
    with pytest.raises(ToolError) as exc:
        _run(reservation_cancel(_ctx(), 1))
    payload = json.loads(str(exc.value))
    assert payload["error_code"] == "WRITE_RESULT_UNKNOWN"
    assert "取消" in payload["message"]
    assert calls["n"] == 1
    _run(client.aclose())


def test_missing_token_does_not_call_http(monkeypatch):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json={"code": 200, "message": "ok", "data": None})

    client = _install(monkeypatch, handler)
    with pytest.raises(ToolError) as exc:
        _run(reservation_create(_FakeContext({}), **CREATE_ARGS))
    assert "AUTH_REQUIRED" in str(exc.value)
    assert calls["n"] == 0
    _run(client.aclose())


def test_invalid_argument_does_not_call_http(monkeypatch):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json={"code": 200, "data": None})

    client = _install(monkeypatch, handler)
    bad_cases = [
        dict(CREATE_ARGS, date="2026-13-01"),
        dict(CREATE_ARGS, start_time="10:60"),
        dict(CREATE_ARGS, end_time="09:00"),
        dict(CREATE_ARGS, people_count=0),
        dict(CREATE_ARGS, lab_id=True),
        dict(CREATE_ARGS, remark="x" * 256),
    ]
    for args in bad_cases:
        with pytest.raises(ToolError) as exc:
            _run(reservation_create(_ctx(), **args))
        assert json.loads(str(exc.value))["error_code"] == "INVALID_ARGUMENT"
    with pytest.raises(ToolError) as exc:
        _run(reservation_check_out(_ctx(), 1, "y" * 256))
    assert json.loads(str(exc.value))["error_code"] == "INVALID_ARGUMENT"
    assert calls["n"] == 0
    _run(client.aclose())


def test_write_logs_omit_token_body_and_key(monkeypatch, caplog):
    client = _install(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            json={
                "code": 200,
                "message": "ok",
                "data": {"id": 1, "status": 0, "status_text": "待审核"},
            },
        ),
    )
    remark = "secret-remark-token"
    with caplog.at_level("INFO"):
        _run(reservation_create(_ctx(), **dict(CREATE_ARGS, remark=remark)))
    text = caplog.text
    assert "Bearer tok" not in text
    assert remark not in text
    assert "idempotency" not in text.lower()
    _run(client.aclose())
