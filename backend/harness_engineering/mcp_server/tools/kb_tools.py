"""知识库检索工具。只返回候选，不判断文档能否回答问题。"""

from __future__ import annotations

import json

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError

from ..http_base import FORWARDED_REASON_CODES, api_post, get_auth_header
from ._common import invalid_argument

# 这些上游失败如果原样抛出，UPSTREAM_UNAVAILABLE 会让整轮 SSE 终止。
# 知识库挂了只说明暂不可用，鉴权失败仍按原错误码交给 L0。
_KB_DOWNGRADE = {
    "UPSTREAM_UNAVAILABLE",
    "BAD_RESPONSE",
    "BUSINESS_ERROR",
    "BUSINESS_ERROR_HTTP",
}


def _error_code(exc: BaseException) -> str | None:
    try:
        payload = json.loads(str(exc))
    except (json.JSONDecodeError, TypeError):
        return None
    if isinstance(payload, dict):
        code = payload.get("error_code")
        return code if isinstance(code, str) else None
    return None


def _kb_unavailable(exc: ToolError) -> ToolError:
    """把知识库上游故障收成 KB_UNAVAILABLE，避免整轮对话被掐断。"""
    if _error_code(exc) in _KB_DOWNGRADE:
        return ToolError(FORWARDED_REASON_CODES["KB_UNAVAILABLE"])
    return exc


async def search_lab_docs(ctx: Context, query: str) -> str:
    """检索学生可见的规则说明。无候选是正常结果。"""
    cleaned = (query or "").strip()
    if not cleaned:
        raise invalid_argument("query 不能为空")
    if len(cleaned) > 200:
        raise invalid_argument("query 不能超过 200 个字")
    try:
        data = await api_post(
            "/api/ai/kb/search",
            {"query": cleaned},
            auth=get_auth_header(ctx),
        )
    except ToolError as exc:
        raise _kb_unavailable(exc) from exc
    if not isinstance(data, dict):
        raise ToolError(FORWARDED_REASON_CODES["KB_UNAVAILABLE"])
    raw_hits = data.get("hits") or []
    if not isinstance(raw_hits, list):
        raise ToolError(FORWARDED_REASON_CODES["KB_UNAVAILABLE"])
    hits = []
    for hit in raw_hits:
        if not isinstance(hit, dict):
            raise ToolError(FORWARDED_REASON_CODES["KB_UNAVAILABLE"])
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
