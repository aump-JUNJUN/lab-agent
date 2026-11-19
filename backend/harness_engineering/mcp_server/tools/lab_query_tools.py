"""实验室详情、某日开放状态、周作息。只读。"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError

from ..http_base import BAD_RESPONSE, api_get, get_auth_header
from ._common import invalid_argument, truncate

_DETAIL_FIELDS = (
    "id",
    "name",
    "location",
    "capacity",
    "open_time",
    "close_time",
    "status",
    "type",
    "is_open_today",
    "open_time_today",
    "close_time_today",
    "closure_reason_today",
)

_WEEKDAY_TEXT = {
    1: "周一",
    2: "周二",
    3: "周三",
    4: "周四",
    5: "周五",
    6: "周六",
    7: "周日",
}


def _require_date(value: str) -> str:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise invalid_argument("date 必须是 YYYY-MM-DD") from exc
    if parsed.isoformat() != value:
        raise invalid_argument("date 必须是 YYYY-MM-DD")
    return value


def _require_dict(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ToolError(BAD_RESPONSE)
    return data


async def lab_get_detail(ctx: Context, lab_id: int) -> str:
    """查询一间实验室的详情。不返回图片路径。"""
    data = _require_dict(
        await api_get(f"/api/lab/{lab_id}", auth=get_auth_header(ctx))
    )
    item = {key: data.get(key) for key in _DETAIL_FIELDS}
    item["description"] = truncate(data.get("description"), 200)
    return json.dumps(item, ensure_ascii=False)


async def lab_get_open_status(ctx: Context, lab_id: int, date: str) -> str:
    """查询某间实验室在指定日期是否开放。date 为 YYYY-MM-DD。"""
    day = _require_date(date)
    data = _require_dict(
        await api_get(
            f"/api/lab/{lab_id}/open-status",
            {"date": day},
            auth=get_auth_header(ctx),
        )
    )
    payload = {
        "lab_id": data.get("lab_id"),
        "lab_name": data.get("lab_name"),
        "date": data.get("date"),
        "is_open": data.get("is_open"),
        "open_time": data.get("open_time"),
        "close_time": data.get("close_time"),
        "reason_code": data.get("reason_code"),
        "message": data.get("message"),
        "closure_reason": data.get("closure_reason"),
    }
    return json.dumps(payload, ensure_ascii=False)


async def lab_get_weekly_schedule(ctx: Context, lab_id: int) -> str:
    """查询一间实验室周一到周日的作息。先确认实验室存在。"""
    auth = get_auth_header(ctx)
    detail = _require_dict(await api_get(f"/api/lab/{lab_id}", auth=auth))
    schedule = await api_get(f"/api/lab/{lab_id}/schedule", auth=auth)
    if not isinstance(schedule, list):
        raise ToolError(BAD_RESPONSE)
    days = []
    for row in schedule:
        if not isinstance(row, dict):
            raise ToolError(BAD_RESPONSE)
        weekday = row.get("weekday")
        days.append(
            {
                "weekday": weekday,
                "weekday_text": _WEEKDAY_TEXT.get(weekday),
                "is_open": bool(row.get("is_open")),
                "open_time": row.get("open_time"),
                "close_time": row.get("close_time"),
            }
        )
    days.sort(key=lambda item: item["weekday"] or 0)
    payload = {
        "lab_id": lab_id,
        "lab_name": detail.get("name"),
        "days": days,
    }
    return json.dumps(payload, ensure_ascii=False)


def register_lab_query_tools(mcp: FastMCP) -> None:
    mcp.tool()(lab_get_detail)
    mcp.tool()(lab_get_open_status)
    mcp.tool()(lab_get_weekly_schedule)
