"""培训私有只读工具：training_list_mine。

身份不从参数来，只从 Authorization 透传到 /api/training/my；
业务 service 已写死 user_id == current_user.id。
"""

from __future__ import annotations

import json
from typing import Any

from fastmcp import Context, FastMCP

from ..http_base import api_get, get_auth_header

# 投影给模型看的字段：刻意去掉 user_id / user_name / created_by 等身份信息
_ITEM_FIELDS = (
    "id",
    "equipment_id",
    "equipment_name",
    "lab_id",
    "lab_name",
    "require_training",
    "passed_at",
    "expires_at",
    "status",
    "remark",
)


def _truncate(text: str | None, limit: int = 120) -> str | None:
    if text is None:
        return None
    if len(text) <= limit:
        return text
    return text[:limit]


def _clamp_page(page: int) -> int:
    return max(1, int(page))


def _clamp_page_size(page_size: int, *, upper: int = 50) -> int:
    return min(max(1, int(page_size)), upper)


def _project_item(raw: dict[str, Any]) -> dict[str, Any]:
    item = {key: raw.get(key) for key in _ITEM_FIELDS}
    item["remark"] = _truncate(item.get("remark"))
    return item


async def training_list_mine(
    ctx: Context,
    page: int = 1,
    page_size: int = 20,
) -> str:
    """查询当前登录用户自己的设备安全培训记录（只读）。

    Args:
        page: 页码，从 1 开始。
        page_size: 每页条数，最大 50。
    """
    page = _clamp_page(page)
    page_size = _clamp_page_size(page_size)

    # 只走「我的」接口，绝不调 /api/training/list（那是管理员可按 user_id 查的）
    data = await api_get(
        "/api/training/my",
        {"page": page, "page_size": page_size},
        auth=get_auth_header(ctx),
    )
    if not isinstance(data, dict):
        data = {}

    # 业务 PageResponse 用 list；工具对外统一成 items，方便 Agent 消费
    items_raw = data.get("list") or data.get("items") or []
    items = [_project_item(item) for item in items_raw if isinstance(item, dict)]
    payload = {
        "total": data.get("total", len(items)),
        "page": page,
        "page_size": page_size,
        "items": items,
    }
    return json.dumps(payload, ensure_ascii=False)


def register_training_tools(mcp: FastMCP) -> None:
    """注册培训私有只读工具到 FastMCP。"""
    mcp.tool()(training_list_mine)
