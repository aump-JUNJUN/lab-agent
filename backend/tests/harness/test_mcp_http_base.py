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


def test_api_post_success_sends_json_body(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["body"] = json.loads(request.content.decode("utf-8"))
        seen["query"] = request.url.query
        assert request.headers.get("authorization") == "Bearer tok"
        return httpx.Response(
            200,
            json={"code": 200, "message": "ok", "data": {"hits": []}},
        )

    client = httpx.AsyncClient(
        base_url="http://test",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    monkeypatch.setattr(http_base, "_client", client)
    data = _run(
        http_base.api_post(
            "/api/ai/kb/search",
            {"query": "爽约"},
            auth="Bearer tok",
        )
    )
    assert data == {"hits": []}
    assert seen["method"] == "POST"
    assert seen["body"] == {"query": "爽约"}
    assert seen["query"] in ("", b"")
    _run(client.aclose())


def test_api_post_forwards_kb_unavailable(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "code": 503,
                "message": "知识库暂时不可用",
                "data": {"reason_code": "KB_UNAVAILABLE", "details": {}},
            },
        )

    client = httpx.AsyncClient(
        base_url="http://test",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    monkeypatch.setattr(http_base, "_client", client)
    with pytest.raises(ToolError) as exc:
        _run(http_base.api_post("/api/ai/kb/search", {"query": "x"}, auth="Bearer tok"))
    payload = json.loads(str(exc.value))
    assert payload["error_code"] == "KB_UNAVAILABLE"
    _run(client.aclose())


def test_api_post_does_not_log_token_or_body(monkeypatch, caplog):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"code": 200, "message": "ok", "data": {"hits": []}},
        )

    client = httpx.AsyncClient(
        base_url="http://test",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    monkeypatch.setattr(http_base, "_client", client)
    with caplog.at_level("INFO"):
        _run(
            http_base.api_post(
                "/api/ai/kb/search",
                {"query": "secret-query"},
                auth="Bearer super-secret-token",
            )
        )
    text = caplog.text
    assert "super-secret-token" not in text
    assert "secret-query" not in text
    _run(client.aclose())


def _client(handler, monkeypatch):
    client = httpx.AsyncClient(
        base_url="http://test",
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    monkeypatch.setattr(http_base, "_client", client)
    return client


def test_api_put_success_returns_data(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT"
        assert request.url.path == "/api/reservation/9/cancel"
        return httpx.Response(200, json={"code": 200, "message": "ok", "data": None})

    client = _client(handler, monkeypatch)
    data = _run(
        http_base.api_put("/api/reservation/9/cancel", None, auth="Bearer tok")
    )
    assert data is None
    _run(client.aclose())


def test_api_post_write_timeout_is_unknown(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("slow")

    client = _client(handler, monkeypatch)
    with pytest.raises(ToolError) as exc:
        _run(http_base.api_post("/api/reservation", {"lab_id": 1}, auth="Bearer tok", write=True))
    assert json.loads(str(exc.value))["error_code"] == "WRITE_RESULT_UNKNOWN"
    _run(client.aclose())


def test_api_put_5xx_is_unknown(monkeypatch):
    client = _client(lambda request: httpx.Response(503, text="down"), monkeypatch)
    with pytest.raises(ToolError) as exc:
        _run(http_base.api_put("/api/reservation/1/check-in", None, auth="Bearer tok"))
    assert json.loads(str(exc.value))["error_code"] == "WRITE_RESULT_UNKNOWN"
    _run(client.aclose())


def test_api_post_read_timeout_stays_unavailable(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("slow")

    client = _client(handler, monkeypatch)
    with pytest.raises(ToolError) as exc:
        _run(http_base.api_post("/api/ai/kb/search", {"query": "x"}, auth="Bearer tok"))
    assert json.loads(str(exc.value))["error_code"] == "UPSTREAM_UNAVAILABLE"
    _run(client.aclose())


def test_api_put_401(monkeypatch):
    client = _client(lambda request: httpx.Response(401, text="no"), monkeypatch)
    with pytest.raises(ToolError) as exc:
        _run(http_base.api_put("/api/reservation/1/cancel", None, auth="Bearer bad"))
    assert json.loads(str(exc.value))["error_code"] == "AUTH_EXPIRED"
    _run(client.aclose())


def test_api_put_bad_json_is_unknown(monkeypatch):
    client = _client(lambda request: httpx.Response(200, content=b"not-json"), monkeypatch)
    with pytest.raises(ToolError) as exc:
        _run(http_base.api_put("/api/reservation/1/cancel", None, auth="Bearer tok"))
    assert json.loads(str(exc.value))["error_code"] == "WRITE_RESULT_UNKNOWN"
    _run(client.aclose())


def test_api_put_4xx_keeps_message(monkeypatch):
    client = _client(
        lambda request: httpx.Response(
            409,
            json={
                "code": 409,
                "message": "当前状态不能取消",
                "data": {"reason_code": "INVALID_STATUS"},
            },
        ),
        monkeypatch,
    )
    with pytest.raises(ToolError) as exc:
        _run(http_base.api_put("/api/reservation/1/cancel", None, auth="Bearer tok"))
    payload = json.loads(str(exc.value))
    assert payload["error_code"] == "BUSINESS_ERROR"
    assert payload["message"] == "当前状态不能取消"
    assert payload["reason_code"] == "INVALID_STATUS"
    _run(client.aclose())


def test_api_put_does_not_log_token_or_body(monkeypatch, caplog):
    client = _client(
        lambda request: httpx.Response(200, json={"code": 200, "message": "ok", "data": None}),
        monkeypatch,
    )
    with caplog.at_level("INFO"):
        _run(
            http_base.api_put(
                "/api/reservation/1/check-out",
                {"usage_note": "secret-note"},
                auth="Bearer super-secret-token",
            )
        )
    assert "super-secret-token" not in caplog.text
    assert "secret-note" not in caplog.text
    _run(client.aclose())
