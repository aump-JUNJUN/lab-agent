"""http_base 单元测试：MockTransport，不依赖真实后端。"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastmcp.exceptions import ToolError

from harness_engineering.mcp_server import http_base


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


@pytest.fixture(autouse=True)
def _reset_client():
    _run(http_base.close_client())
    yield
    _run(http_base.close_client())


def test_get_auth_header_ok():
    ctx = _FakeContext({"authorization": "Bearer abc"})
    assert http_base.get_auth_header(ctx) == "Bearer abc"


def test_get_auth_header_missing():
    ctx = _FakeContext({})
    with pytest.raises(ToolError) as exc:
        http_base.get_auth_header(ctx)
    assert "AUTH_REQUIRED" in str(exc.value)


def test_api_get_success_returns_data(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("authorization") == "Bearer tok"
        assert "keywords" not in request.url.params
        return httpx.Response(
            200,
            json={"code": 200, "message": "ok", "data": {"list": [], "total": 0}},
        )

    transport = httpx.MockTransport(handler)
    client = httpx.AsyncClient(
        base_url="http://test",
        transport=transport,
        trust_env=False,
    )
    monkeypatch.setattr(http_base, "_client", client)

    data = _run(
        http_base.api_get(
            "/api/lab/list",
            {"keywords": None, "page": 1},
            auth="Bearer tok",
        )
    )
    assert data == {"list": [], "total": 0}
    _run(client.aclose())


def test_api_get_business_code_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"code": 403, "message": "无权限", "data": None},
        )

    client = httpx.AsyncClient(
        base_url="http://test",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    monkeypatch.setattr(http_base, "_client", client)

    with pytest.raises(ToolError) as exc:
        _run(http_base.api_get("/api/lab/list", auth="Bearer tok"))
    payload = json.loads(str(exc.value))
    assert payload["error_code"] == "BUSINESS_ERROR"
    assert payload["message"] == "业务查询未成功"
    _run(client.aclose())


def test_api_get_401(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "unauthorized"})

    client = httpx.AsyncClient(
        base_url="http://test",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    monkeypatch.setattr(http_base, "_client", client)

    with pytest.raises(ToolError) as exc:
        _run(http_base.api_get("/api/lab/list", auth="Bearer bad"))
    assert "AUTH_EXPIRED" in str(exc.value)
    _run(client.aclose())


def test_api_get_500(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    client = httpx.AsyncClient(
        base_url="http://test",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    monkeypatch.setattr(http_base, "_client", client)

    with pytest.raises(ToolError) as exc:
        _run(http_base.api_get("/api/lab/list", auth="Bearer tok"))
    assert "UPSTREAM_UNAVAILABLE" in str(exc.value)
    _run(client.aclose())


def test_api_get_non_json(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="not-json")

    client = httpx.AsyncClient(
        base_url="http://test",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    monkeypatch.setattr(http_base, "_client", client)

    with pytest.raises(ToolError) as exc:
        _run(http_base.api_get("/api/lab/list", auth="Bearer tok"))
    assert "BAD_RESPONSE" in str(exc.value)
    _run(client.aclose())


def test_api_get_network_error(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    client = httpx.AsyncClient(
        base_url="http://test",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    monkeypatch.setattr(http_base, "_client", client)

    with pytest.raises(ToolError) as exc:
        _run(http_base.api_get("/api/lab/list", auth="Bearer tok"))
    assert "UPSTREAM_UNAVAILABLE" in str(exc.value)
    _run(client.aclose())
