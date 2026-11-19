"""知识库 MCP 工具。"""

from __future__ import annotations

import asyncio
import inspect
import json

import pytest
from fastmcp.exceptions import ToolError

from harness_engineering.mcp_server.http_base import (
    AUTH_EXPIRED,
    FORWARDED_REASON_CODES,
    UPSTREAM_UNAVAILABLE,
)
from harness_engineering.mcp_server.tools import kb_tools


class _FakeContext:
    def __init__(self):
        self.request_context = type(
            "Ctx",
            (),
            {"request": type("Req", (), {"headers": {"authorization": "Bearer tok"}})()},
        )()


def _run(coro):
    return asyncio.run(coro)


def test_signature_is_only_query():
    params = inspect.signature(kb_tools.search_lab_docs).parameters
    assert list(params) == ["ctx", "query"]


def test_search_posts_query_and_whitelists_hits(monkeypatch):
    captured = {}

    async def fake_api_post(path, json_body=None, *, auth):
        captured["path"] = path
        captured["body"] = json_body
        return {
            "query": "爽约",
            "has_candidates": True,
            "hits": [
                {
                    "source": "爽约与限制.md",
                    "score": 0.77,
                    "content": "正文",
                    "path": "E:/secret/爽约与限制.md",
                }
            ],
            "debug": True,
        }

    monkeypatch.setattr(kb_tools, "api_post", fake_api_post)
    payload = json.loads(_run(kb_tools.search_lab_docs(_FakeContext(), "  爽约  ")))
    assert captured["path"] == "/api/ai/kb/search"
    assert captured["body"] == {"query": "爽约"}
    assert payload["has_candidates"] is True
    assert set(payload["hits"][0]) == {"source", "score", "content"}
    assert "debug" not in payload


def test_empty_and_long_query_rejected(monkeypatch):
    async def fake_api_post(*args, **kwargs):
        raise AssertionError("should not call")

    monkeypatch.setattr(kb_tools, "api_post", fake_api_post)
    with pytest.raises(ToolError) as exc:
        _run(kb_tools.search_lab_docs(_FakeContext(), "   "))
    assert "INVALID_ARGUMENT" in str(exc.value)
    with pytest.raises(ToolError) as exc:
        _run(kb_tools.search_lab_docs(_FakeContext(), "问" * 201))
    assert "INVALID_ARGUMENT" in str(exc.value)


def test_kb_unavailable_is_not_swallowed(monkeypatch):
    async def fake_api_post(*args, **kwargs):
        raise ToolError(FORWARDED_REASON_CODES["KB_UNAVAILABLE"])

    monkeypatch.setattr(kb_tools, "api_post", fake_api_post)
    with pytest.raises(ToolError) as exc:
        _run(kb_tools.search_lab_docs(_FakeContext(), "爽约"))
    assert "KB_UNAVAILABLE" in str(exc.value)


def test_upstream_error_becomes_kb_unavailable(monkeypatch):
    async def fake_api_post(*args, **kwargs):
        raise ToolError(UPSTREAM_UNAVAILABLE)

    monkeypatch.setattr(kb_tools, "api_post", fake_api_post)
    with pytest.raises(ToolError) as exc:
        _run(kb_tools.search_lab_docs(_FakeContext(), "爽约"))
    assert "KB_UNAVAILABLE" in str(exc.value)
    assert "UPSTREAM_UNAVAILABLE" not in str(exc.value)


def test_auth_expired_is_not_downgraded(monkeypatch):
    async def fake_api_post(*args, **kwargs):
        raise ToolError(AUTH_EXPIRED)

    monkeypatch.setattr(kb_tools, "api_post", fake_api_post)
    with pytest.raises(ToolError) as exc:
        _run(kb_tools.search_lab_docs(_FakeContext(), "爽约"))
    assert "AUTH_EXPIRED" in str(exc.value)
    assert "KB_UNAVAILABLE" not in str(exc.value)


def test_no_candidates_is_success(monkeypatch):
    async def fake_api_post(*args, **kwargs):
        return {"query": "量子实验室", "has_candidates": False, "hits": []}

    monkeypatch.setattr(kb_tools, "api_post", fake_api_post)
    payload = json.loads(_run(kb_tools.search_lab_docs(_FakeContext(), "量子实验室")))
    assert payload["has_candidates"] is False
    assert payload["hits"] == []
