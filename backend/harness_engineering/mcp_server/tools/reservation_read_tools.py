"""预约只读工具：可约查询、我的预约、爽约状态。"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError

from ..http_base import BAD_RESPONSE, api_get, get_auth_header
from ._common import clamp_page, clamp_page_size, clean_text, invalid_argument

_BRIEF_FIELDS = (
    "id",
    "lab_id",
    "lab_name",
    "date",
    "start_time",
    "end_time",
    "purpose",
    "people_count",
    "status",
    "status_text",
    "next_action",
    "reason",
)

_NO_SHOW_FIELDS = (
    "count",
    "limit",
    "window_days",
    "window_start",
    "blocked",
    "remaining",
)


def _require_date(value: str) -> str:
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise invalid_argument("date 必须是 YYYY-MM-DD") from exc
    if parsed.strftime("%Y-%m-%d") != value:
        raise invalid_argument("date 必须是 YYYY-MM-DD")
    return value


def _require_hhmm(value: str, field: str) -> str:
    try:
        parsed = datetime.strptime(value, "%H:%M")
    except ValueError as exc:
        raise invalid_argument(f"{field} 必须是 HH:MM") from exc
    if parsed.strftime("%H:%M") != value:
        raise invalid_argument(f"{field} 必须是 HH:MM")
    return value


def _project_items(raw_items: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        raise ToolError(BAD_RESPONSE)
    items = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            raise ToolError(BAD_RESPONSE)
        equipments = []
        nested = raw.get("items") or []
        if not isinstance(nested, list):
            raise ToolError(BAD_RESPONSE)
        for row in nested:
            if not isinstance(row, dict):
                raise ToolError(BAD_RESPONSE)
            equipments.append(
                {
                    "equipment_id": row.get("equipment_id"),
                    "equipment_name": row.get("equipment_name"),
                    "quantity": row.get("quantity"),
                }
            )
        item = {key: raw.get(key) for key in _BRIEF_FIELDS}
        item["items"] = equipments
        items.append(item)
    return items


async def reservation_check_availability(
    ctx: Context,
    date: str,
    start_time: str,
    end_time: str,
    people_count: int = 1,
    lab_id: int | None = None,
    lab_keywords: str | None = None,
    equipment_keywords: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> str:
    """查询某时段能不能约。剩余座位和失败原因由后端返回，工具不自行计算。"""
    day = _require_date(date)
    start = _require_hhmm(start_time, "start_time")
    end = _require_hhmm(end_time, "end_time")
    if end <= start:
        raise invalid_argument("end_time 必须晚于 start_time")
    if people_count < 1:
        raise invalid_argument("people_count 必须大于等于 1")
    if lab_id is not None and lab_id < 1:
        raise invalid_argument("lab_id 必须大于等于 1")
    page = clamp_page(page)
    page_size = clamp_page_size(page_size)
    data = await api_get(
        "/api/reservation/availability",
        {
            "date": day,
            "start_time": start,
            "end_time": end,
            "people_count": people_count,
            "lab_id": lab_id,
            "lab_keywords": clean_text(lab_keywords),
            "equipment_keywords": clean_text(equipment_keywords),
            "page": page,
            "page_size": page_size,
        },
        auth=get_auth_header(ctx),
    )
    if not isinstance(data, dict):
        raise ToolError(BAD_RESPONSE)
    raw_items = data.get("list")
    if raw_items is None:
        raw_items = []
    if not isinstance(raw_items, list):
        raise ToolError(BAD_RESPONSE)
    payload = {
        "date": day,
        "start_time": start,
        "end_time": end,
        "people_count": people_count,
        "total": data.get("total", len(raw_items)),
        "page": page,
        "page_size": page_size,
        "items": raw_items,
    }
    return json.dumps(payload, ensure_ascii=False)


async def reservation_list_mine(
    ctx: Context,
    scope: str = "upcoming",
    status: int | None = None,
    page: int = 1,
    page_size: int = 20,
) -> str:
    """查询当前登录用户自己的预约。upcoming 为近 7 天占用中的预约。"""
    if scope not in ("upcoming", "all"):
        raise invalid_argument("scope 只允许 upcoming 或 all")
    if status is not None and status not in range(8):
        raise invalid_argument("status 必须是 0 到 7")
    auth = get_auth_header(ctx)
    if scope == "upcoming":
        data = await api_get(
            "/api/reservation/mine-summary",
            {"days": 7},
            auth=auth,
        )
        if not isinstance(data, dict):
            raise ToolError(BAD_RESPONSE)
        by_status = data.get("by_status") or []
        if not isinstance(by_status, list):
            raise ToolError(BAD_RESPONSE)
        payload = {
            "scope": "upcoming",
            "total": data.get("total", 0),
            "by_status": by_status,
            "items": _project_items(data.get("upcoming") or []),
        }
        return json.dumps(payload, ensure_ascii=False)

    page = clamp_page(page)
    page_size = clamp_page_size(page_size)
    params: dict[str, Any] = {
        "page": page,
        "page_size": page_size,
    }
    if status is not None:
        params["status"] = status
    data = await api_get("/api/reservation/mine", params, auth=auth)
    if not isinstance(data, dict):
        raise ToolError(BAD_RESPONSE)
    items = _project_items(data.get("list") or [])
    payload = {
        "scope": "all",
        "total": data.get("total", len(items)),
        "page": page,
        "page_size": page_size,
        "items": items,
    }
    return json.dumps(payload, ensure_ascii=False)


async def reservation_no_show_status(ctx: Context) -> str:
    """查询当前登录用户的未核销爽约次数和是否被限制新预约。"""
    data = await api_get(
        "/api/reservation/no-show-status",
        auth=get_auth_header(ctx),
    )
    if not isinstance(data, dict):
        raise ToolError(BAD_RESPONSE)
    payload = {key: data.get(key) for key in _NO_SHOW_FIELDS}
    payload["blocked"] = bool(payload.get("blocked"))
    return json.dumps(payload, ensure_ascii=False)


def register_reservation_read_tools(mcp: FastMCP) -> None:
    mcp.tool()(reservation_check_availability)
    mcp.tool()(reservation_list_mine)
    mcp.tool()(reservation_no_show_status)
