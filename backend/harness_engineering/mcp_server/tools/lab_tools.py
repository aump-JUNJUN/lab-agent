"""实验室公共只读工具：lab_list / lab_get_today。"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError

from ..http_base import api_get, get_auth_header

_LAB_ITEM_FIELDS = (
    "id",
    "name",
    "description",
    "location",
    "capacity",
    "type",
    "status",
    "is_open_today",
    "open_time_today",
    "close_time_today",
    "closure_reason_today",
)

_TODAY_OPEN_FIELDS = (
    "id",
    "name",
    "location",
    "capacity",
    "type",
    "is_open_today",
    "open_time_today",
    "close_time_today",
    "closure_reason_today",
)


def _truncate(text: str | None, limit: int = 120) -> str | None:
    if text is None:
        return None
    if len(text) <= limit:
        return text
    return text[:limit]


def _project_lab_item(raw: dict[str, Any]) -> dict[str, Any]:
    item = {key: raw.get(key) for key in _LAB_ITEM_FIELDS}
    item["description"] = _truncate(item.get("description"))
    return item


def _project_today_open(raw: dict[str, Any]) -> dict[str, Any]:
    return {key: raw.get(key) for key in _TODAY_OPEN_FIELDS}


def _project_today_closed(raw: dict[str, Any]) -> dict[str, Any]:
    reason = raw.get("closure_reason_today") or "今日不开放"
    return {
        "id": raw.get("id"),
        "name": raw.get("name"),
        "closure_reason_today": reason,
    }


def _normalize_keywords(keywords: str | None) -> str | None:
    if keywords is None:
        return None
    cleaned = keywords.strip()
    return cleaned or None


def _normalize_status(status: int | None) -> int | None:
    if status is None or status == 1:
        return status
    raise ToolError(
        json.dumps(
            {
                "error_code": "INVALID_STATUS",
                "message": "status 只允许 1（启用）或省略（全部）",
            },
            ensure_ascii=False,
        )
    )


def _clamp_page(page: int) -> int:
    return max(1, int(page))


def _clamp_page_size(page_size: int, *, upper: int = 50) -> int:
    return min(max(1, int(page_size)), upper)


async def lab_list(
    ctx: Context,
    keywords: str | None = None,
    status: int | None = 1,
    page: int = 1,
    page_size: int = 20,
) -> str:
    """分页查询实验室目录（公共数据，按名称模糊匹配）。

    Args:
        keywords: 实验室名称关键字，可选。
        status: 只允许 1（启用）或省略表示全部；不接受 0。
        page: 页码，从 1 开始。
        page_size: 每页条数，最大 50。
    """
    keywords = _normalize_keywords(keywords)
    status = _normalize_status(status)
    page = _clamp_page(page)
    page_size = _clamp_page_size(page_size)

    data = await api_get(
        "/api/lab/list",
        {
            "page": page,
            "page_size": page_size,
            "keywords": keywords,
            "status": status,
        },
        auth=get_auth_header(ctx),
    )
    if not isinstance(data, dict):
        data = {}
    items_raw = data.get("list") or []
    items = [_project_lab_item(item) for item in items_raw if isinstance(item, dict)]
    payload = {
        "total": data.get("total", len(items)),
        "page": page,
        "page_size": page_size,
        "items": items,
    }
    return json.dumps(payload, ensure_ascii=False)


async def lab_get_today(ctx: Context) -> str:
    """查询今天开放的实验室（公共数据）。日期以服务器本地时区为准。"""
    auth = get_auth_header(ctx)
    page_size = 100
    max_pages = 10
    all_items: list[dict[str, Any]] = []
    truncated = False

    for page in range(1, max_pages + 1):
        data = await api_get(
            "/api/lab/list",
            {
                "page": page,
                "page_size": page_size,
                "status": 1,
            },
            auth=auth,
        )
        if not isinstance(data, dict):
            data = {}
        batch = data.get("list") or []
        for item in batch:
            if isinstance(item, dict):
                all_items.append(item)

        total = int(data.get("total") or 0)
        if page * page_size >= total:
            break
        if page == max_pages and page * page_size < total:
            truncated = True

    open_labs: list[dict[str, Any]] = []
    closed_labs: list[dict[str, Any]] = []
    for item in all_items:
        if item.get("is_open_today") is True:
            open_labs.append(_project_today_open(item))
        else:
            closed_labs.append(_project_today_closed(item))

    payload = {
        "date": date.today().isoformat(),
        "total_labs": len(all_items),
        "open_count": len(open_labs),
        "closed_count": len(closed_labs),
        "truncated": truncated,
        "open_labs": open_labs,
        "closed_labs": closed_labs,
    }
    return json.dumps(payload, ensure_ascii=False)


def register_lab_tools(mcp: FastMCP) -> None:
    """注册实验室只读工具到 FastMCP。"""
    mcp.tool()(lab_list)
    mcp.tool()(lab_get_today)
