"""mcp_client 单元测试：不连真实 MCP。"""

from __future__ import annotations

import asyncio
import logging

from langchain_core.tools import StructuredTool

from harness_engineering.agent.tools import mcp_client


def _run(coro):
    return asyncio.run(coro)


def _fake_tool(name: str):
    return StructuredTool.from_function(
        func=lambda: name,
        name=name,
        description=name,
    )


class _FakeClient:
    def __init__(self, config):
        self.config = config

    async def get_tools(self):
        return [_fake_tool("lab_list"), _fake_tool("lab_get_today")]


def test_empty_token_returns_empty(monkeypatch):
    called = {"n": 0}

    def boom(*_a, **_k):
        called["n"] += 1
        raise AssertionError("should not build client")

    monkeypatch.setattr(mcp_client, "MultiServerMCPClient", boom)
    assert _run(mcp_client.load_mcp_tools("")) == []
    assert _run(mcp_client.load_mcp_tools("   ")) == []
    assert called["n"] == 0


def test_auth_header_bearer_passthrough():
    assert mcp_client._auth_header("abc") == "Bearer abc"
    assert mcp_client._auth_header("Bearer xyz") == "Bearer xyz"
    assert mcp_client._auth_header("bearer xyz") == "bearer xyz"


def test_client_config_has_authorization(monkeypatch):
    captured = {}

    class Client:
        def __init__(self, config):
            captured["config"] = config

        async def get_tools(self):
            return [_fake_tool("lab_list")]

    monkeypatch.setattr(mcp_client, "MultiServerMCPClient", Client)
    tools = _run(mcp_client.load_mcp_tools("tok-1"))
    assert [t.name for t in tools] == ["lab_list"]
    headers = captured["config"]["lab"]["headers"]
    assert headers["Authorization"] == "Bearer tok-1"


def test_retries_then_success(monkeypatch):
    attempts = {"n": 0}

    class Flaky:
        def __init__(self, config):
            pass

        async def get_tools(self):
            attempts["n"] += 1
            if attempts["n"] < 3:
                raise ConnectionError("down")
            return [_fake_tool("lab_list")]

    async def no_sleep(_):
        return None

    monkeypatch.setattr(mcp_client, "MultiServerMCPClient", Flaky)
    monkeypatch.setattr(mcp_client.asyncio, "sleep", no_sleep)
    tools = _run(mcp_client.load_mcp_tools("tok"))
    assert len(tools) == 1
    assert attempts["n"] == 3


def test_all_failures_return_empty(monkeypatch):
    class AlwaysFail:
        def __init__(self, config):
            pass

        async def get_tools(self):
            raise TimeoutError("nope")

    async def no_sleep(_):
        return None

    monkeypatch.setattr(mcp_client, "MultiServerMCPClient", AlwaysFail)
    monkeypatch.setattr(mcp_client.asyncio, "sleep", no_sleep)
    assert _run(mcp_client.load_mcp_tools("tok")) == []


def test_logs_do_not_contain_token(monkeypatch, caplog):
    class Client(_FakeClient):
        pass

    monkeypatch.setattr(mcp_client, "MultiServerMCPClient", Client)
    secret = "super-secret-token-value"
    with caplog.at_level(logging.INFO, logger="lab_agent.agent.mcp"):
        _run(mcp_client.load_mcp_tools(secret))
    joined = "\n".join(r.getMessage() for r in caplog.records)
    assert secret not in joined
    assert "Bearer " + secret not in joined
