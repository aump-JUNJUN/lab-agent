"""预约写工具：创建、取消、签到、签退。

这是一层薄翻译。身份只从本次请求的 Authorization 取，不接收 user_id。
工具做参数格式检查、发一次 HTTP、把结果收成学生能看的字段。
开放时间、容量、培训、爽约、归属和状态机都留在后端。

确认、暂停、恢复是 Agent 的事。这里被调用就是立即写入，工具内部不二次确认，也不自动重试。

四个函数各自那一行文档字符串是模型看到的工具说明，不要把内部流程写进去。
"""

from __future__ import annotations

import json
from typing import Any, Literal

from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError
from pydantic import BaseModel

from ..http_base import WRITE_RESULT_UNKNOWN, api_post, api_put, get_auth_header
from ._common import (
    build_idempotency_key,
    canonical_create_payload,
    invalid_argument,
    require_date,
    require_hhmm,
    require_optional_text,
    require_positive_int,
    rewrite_write_unknown,
    write_projection,
)


class ReservationItemArg(BaseModel):
    """创建时可选的一条设备。数量不填就是 1。"""

    equipment_id: int
    quantity: int = 1


def _item_rows(items: list[ReservationItemArg] | None) -> list[dict[str, int]]:
    """把设备明细收成后端要的列表。没带明细就是空列表，不是错误。

    设备 id 和数量都必须是正整数。True 不能当成 1，这一步在 require_positive_int 里挡住。
    """
    rows = []
    for item in items or []:
        equipment_id = require_positive_int(item.equipment_id, "equipment_id")
        quantity = require_positive_int(item.quantity, "quantity")
        rows.append({"equipment_id": equipment_id, "quantity": quantity})
    return rows


def _create_projection(data: Any) -> str:
    """创建成功只留下 L2.1 的三个字段：id、status、status_text。

    后端信封里可能还有别的内容。工具不把 user_id 这类身份字段交出去。
    三个字段缺一个，或者类型不对，就当成结果未知：请求可能已经写上了，
    但这次响应没法确认是哪一张，调用方应先查我的预约。
    """
    if not isinstance(data, dict):
        raise ToolError(WRITE_RESULT_UNKNOWN)
    reservation_id = data.get("id")
    status = data.get("status")
    status_text = data.get("status_text")
    if isinstance(reservation_id, bool) or not isinstance(reservation_id, int):
        raise ToolError(WRITE_RESULT_UNKNOWN)
    if isinstance(status, bool) or not isinstance(status, int):
        raise ToolError(WRITE_RESULT_UNKNOWN)
    if not isinstance(status_text, str) or not status_text.strip():
        raise ToolError(WRITE_RESULT_UNKNOWN)
    return json.dumps(
        {
            "id": reservation_id,
            "status": status,
            "status_text": status_text,
        },
        ensure_ascii=False,
    )


async def reservation_create(
    ctx: Context,
    lab_id: int,
    date: str,
    start_time: str,
    end_time: str,
    purpose: Literal["class", "graduation", "research", "personal"],
    people_count: int,
    course: str | None = None,
    remark: str | None = None,
    items: list[ReservationItemArg] | None = None,
) -> str:
    """创建一条预约。同一次参数重复调用返回同一张预约，不写第二张。"""
    # 先取 JWT。没有登录凭证就停，后面的校验和 HTTP 都不会发生。
    auth = get_auth_header(ctx)
    # 格式、类型、长度在这里拒绝。开放时间、容量、培训、爽约留给后端。
    lab_id = require_positive_int(lab_id, "lab_id")
    date = require_date(date)
    start_time = require_hhmm(start_time, "start_time")
    end_time = require_hhmm(end_time, "end_time")
    if end_time <= start_time:
        raise invalid_argument("end_time 必须晚于 start_time")
    people_count = require_positive_int(people_count, "people_count")
    course = require_optional_text(course, "course", 100)
    remark = require_optional_text(remark, "remark", 255)
    item_rows = _item_rows(items)
    # 钥匙只由这组参数决定。模型不传 Idempotency-Key，工具自己算。
    canonical = canonical_create_payload(
        lab_id=lab_id,
        date=date,
        start_time=start_time,
        end_time=end_time,
        purpose=purpose,
        people_count=people_count,
        course=course,
        remark=remark,
        items=item_rows,
    )
    key = build_idempotency_key("create", canonical)
    # 请求体用已经去掉空格的值。course、remark 空了就是 None，后端会收成和钥匙相同的空串。
    body = {
        "lab_id": lab_id,
        "date": date,
        "start_time": start_time,
        "end_time": end_time,
        "purpose": purpose,
        "people_count": people_count,
        "course": course,
        "remark": remark,
        "items": item_rows,
    }
    try:
        # write=True：超时、5xx、坏响应是结果未知，不是「上游不可用」。只发这一次。
        data = await api_post(
            "/api/reservation",
            body,
            auth=auth,
            headers={"Idempotency-Key": key},
            write=True,
        )
    except ToolError as exc:
        raise rewrite_write_unknown(exc, "reservation_create") from exc
    try:
        return _create_projection(data)
    except ToolError as exc:
        raise rewrite_write_unknown(exc, "reservation_create") from exc


async def reservation_cancel(ctx: Context, reservation_id: int) -> str:
    """取消一条本人的待审核预约。重复取消由后端返回业务错误。"""
    # 取消针对已经存在的预约。第二次会被状态机拒绝，所以不带幂等钥匙。
    auth = get_auth_header(ctx)
    reservation_id = require_positive_int(reservation_id, "reservation_id")
    try:
        await api_put(
            f"/api/reservation/{reservation_id}/cancel",
            None,
            auth=auth,
        )
    except ToolError as exc:
        raise rewrite_write_unknown(exc, "reservation_cancel") from exc
    # 后端成功时 data 为空。已取消是这次操作确定的后置状态。
    return json.dumps(
        write_projection("reservation_cancel", reservation_id),
        ensure_ascii=False,
    )


async def reservation_check_in(ctx: Context, reservation_id: int) -> str:
    """签到。是否在签到窗口内由后端判断。"""
    # 只接受已通过的预约，窗口和归属都由后端判断。重复签到返回业务错误。
    auth = get_auth_header(ctx)
    reservation_id = require_positive_int(reservation_id, "reservation_id")
    try:
        await api_put(
            f"/api/reservation/{reservation_id}/check-in",
            None,
            auth=auth,
        )
    except ToolError as exc:
        raise rewrite_write_unknown(exc, "reservation_check_in") from exc
    return json.dumps(
        write_projection("reservation_check_in", reservation_id),
        ensure_ascii=False,
    )


async def reservation_check_out(
    ctx: Context,
    reservation_id: int,
    usage_note: str | None = None,
) -> str:
    """签退。空备注不发送正文。"""
    # 只接受使用中的预约。备注可空；空串不发 body，超长在工具层拒绝。
    auth = get_auth_header(ctx)
    reservation_id = require_positive_int(reservation_id, "reservation_id")
    note = require_optional_text(usage_note, "usage_note", 255)
    body = {"usage_note": note} if note else None
    try:
        await api_put(
            f"/api/reservation/{reservation_id}/check-out",
            body,
            auth=auth,
        )
    except ToolError as exc:
        raise rewrite_write_unknown(exc, "reservation_check_out") from exc
    return json.dumps(
        write_projection("reservation_check_out", reservation_id),
        ensure_ascii=False,
    )


def register_reservation_write_tools(mcp: FastMCP) -> None:
    """MCP 启动就注册这四个写工具。Agent 在 L2.4 之前不把它们挂到子 Agent 上。"""
    mcp.tool()(reservation_create)
    mcp.tool()(reservation_cancel)
    mcp.tool()(reservation_check_in)
    mcp.tool()(reservation_check_out)
