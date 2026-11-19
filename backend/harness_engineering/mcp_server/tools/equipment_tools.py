"""设备列表只读工具。"""

from __future__ import annotations

import json
from typing import Any

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError

from ..http_base import BAD_RESPONSE, api_get, get_auth_header
from ._common import clamp_page, clamp_page_size, clean_text, invalid_argument, truncate

_ITEM_FIELDS = (
    "id",
    "lab_id",
    "lab_name",
    "name",
    "spec",
    "quantity",
    "status",
)


async def equipment_list(
    ctx: Context,
    lab_id: int | None = None,
    keywords: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> str:
    """分页查询设备。require_training 只表示制度要求，不代表当前用户已培训。"""
    if lab_id is not None and lab_id < 1:
        raise invalid_argument("lab_id 必须大于等于 1")
    page = clamp_page(page)
    page_size = clamp_page_size(page_size)
    data = await api_get(
        "/api/equipment/list",
        {
            "page": page,
            "page_size": page_size,
            "keywords": clean_text(keywords),
            "lab_id": lab_id,
        },
        auth=get_auth_header(ctx),
    )
    if not isinstance(data, dict):
        raise ToolError(BAD_RESPONSE)
    raw_items = data.get("list") or []
    if not isinstance(raw_items, list):
        raise ToolError(BAD_RESPONSE)
    items = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            raise ToolError(BAD_RESPONSE)
        item: dict[str, Any] = {key: raw.get(key) for key in _ITEM_FIELDS}
        item["description"] = truncate(raw.get("description"), 200)
        item["require_training"] = bool(raw.get("require_training"))
        items.append(item)
    payload = {
        "total": data.get("total", len(items)),
        "page": page,
        "page_size": page_size,
        "items": items,
    }
    return json.dumps(payload, ensure_ascii=False)


def register_equipment_tools(mcp: FastMCP) -> None:
    mcp.tool()(equipment_list)
