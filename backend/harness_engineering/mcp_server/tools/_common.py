"""新工具共用的分页、截断和参数错误。L0 工具暂不改用这里。"""

from __future__ import annotations

import json

from fastmcp.exceptions import ToolError


def clamp_page(page: int) -> int:
    return max(1, int(page))


def clamp_page_size(page_size: int, upper: int = 50) -> int:
    return min(max(1, int(page_size)), upper)


def clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def truncate(value: str | None, limit: int = 120) -> str | None:
    if value is None:
        return None
    if len(value) <= limit:
        return value
    return value[:limit]


def invalid_argument(message: str) -> ToolError:
    return ToolError(
        json.dumps(
            {"error_code": "INVALID_ARGUMENT", "message": message},
            ensure_ascii=False,
        )
    )
