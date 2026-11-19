"""知识库检索工具。只返回候选，不判断文档能否回答问题。"""

from __future__ import annotations

import json

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError

from ..http_base import BAD_RESPONSE, api_post, get_auth_header
from ._common import invalid_argument


async def search_lab_docs(ctx: Context, query: str) -> str:
    """检索学生可见的规则说明。无候选是正常结果。"""
    cleaned = (query or "").strip()
    if not cleaned:
        raise invalid_argument("query 不能为空")
    if len(cleaned) > 200:
        raise invalid_argument("query 不能超过 200 个字")
    data = await api_post(
        "/api/ai/kb/search",
        {"query": cleaned},
        auth=get_auth_header(ctx),
    )
    if not isinstance(data, dict):
        raise ToolError(BAD_RESPONSE)
    raw_hits = data.get("hits") or []
    if not isinstance(raw_hits, list):
        raise ToolError(BAD_RESPONSE)
    hits = []
    for hit in raw_hits:
        if not isinstance(hit, dict):
            raise ToolError(BAD_RESPONSE)
        hits.append(
            {
                "source": hit.get("source"),
                "score": hit.get("score"),
                "content": hit.get("content"),
            }
        )
    payload = {
        "query": data.get("query", cleaned),
        "has_candidates": bool(data.get("has_candidates")),
        "hits": hits,
    }
    return json.dumps(payload, ensure_ascii=False)


def register_kb_tools(mcp: FastMCP) -> None:
    mcp.tool()(search_lab_docs)
