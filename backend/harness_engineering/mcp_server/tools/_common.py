"""MCP 工具共用的整形和错误。

前半段给只读工具：页码夹紧、空串清掉、长文本截断、参数不合法时抛 INVALID_ARGUMENT。
后半段给 L2.2 的写工具：创建参数收成和后端一致的字典、算出 Idempotency-Key、
取消/签到/签退在后端不返回正文时补上后置状态，以及把「结果未知」换成这条操作自己的文案。

这里不访问数据库，也不发 HTTP。账本的插入、回放、失败重试都在后端 idempotency_service。
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from fastmcp.exceptions import ToolError


def clamp_page(page: int) -> int:
    """页码最小是 1。0 和负数都当成第一页，避免把非法页码发给后端。"""
    return max(1, int(page))


def clamp_page_size(page_size: int, upper: int = 50) -> int:
    """每页条数夹在 1 和 upper 之间。默认最多 50，防止一次把整表拉进工具结果。"""
    return min(max(1, int(page_size)), upper)


def clean_text(value: str | None) -> str | None:
    """查询关键字：None、空白都当成没填，调用方就不会把空字符串放进 URL。"""
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def truncate(value: str | None, limit: int = 120) -> str | None:
    """只截返回给模型的长文本，例如实验室简介。不改后端存的原文。"""
    if value is None:
        return None
    if len(value) <= limit:
        return value
    return value[:limit]


def invalid_argument(message: str) -> ToolError:
    """参数在发出 HTTP 之前就错了。这时还没有写入，不能记成 WRITE_RESULT_UNKNOWN。"""
    return ToolError(
        json.dumps(
            {"error_code": "INVALID_ARGUMENT", "message": message},
            ensure_ascii=False,
        )
    )


def require_positive_int(value: Any, field: str) -> int:
    """实验室、人数、预约、设备、数量都必须是大于 0 的整数。

    Python 里 bool 是 int 的子类，True == 1。不先排除 bool，True 会变成数量 1 发出去。
    """
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise invalid_argument(f"{field} 必须是正整数")
    return value


def require_date(value: str) -> str:
    """日期必须是 YYYY-MM-DD，并且和解析后再格式化的结果一致。

    只靠 strptime 时，有的平台会接受 2026-1-1。格式化回来是 2026-01-01，
    和原字符串不同，钥匙和后端看到的日期就会对不上，所以这里直接拒绝。
    """
    text = (value or "").strip()
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d")
    except ValueError as exc:
        raise invalid_argument("date 必须是 YYYY-MM-DD") from exc
    if parsed.strftime("%Y-%m-%d") != text:
        raise invalid_argument("date 必须是 YYYY-MM-DD")
    return text


def require_hhmm(value: str, field: str) -> str:
    """时间必须是 HH:MM。10:00 和 10:00:00 不合并，后端也不把它们当成同一个时间。"""
    text = (value or "").strip()
    try:
        parsed = datetime.strptime(text, "%H:%M")
    except ValueError as exc:
        raise invalid_argument(f"{field} 必须是 HH:MM") from exc
    if parsed.strftime("%H:%M") != text:
        raise invalid_argument(f"{field} 必须是 HH:MM")
    return text


def require_optional_text(value: str | None, field: str, limit: int) -> str | None:
    """课程、备注、签退说明。空串当成没填，超长在这里拒绝。

    超长如果送到数据库，后端可能抛出很难判断「写没写成功」的错误。
    工具层先拦住，调用方看到的是 INVALID_ARGUMENT，可以改短再发。
    """
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) > limit:
        raise invalid_argument(f"{field} 不能超过 {limit} 个字")
    return text


def canonical_create_payload(
    *,
    lab_id: int,
    date: str,
    start_time: str,
    end_time: str,
    purpose: str,
    people_count: int,
    course: str | None,
    remark: str | None,
    items: list[dict[str, int]],
) -> dict[str, Any]:
    """抽出参与「是不是同一次创建」的字段。字段集合必须和后端 canonical_create_payload 一致。

    少一个字段，同一请求会算出另一把钥匙，幂等失效，可能写出第二张预约。
    多一个字段（thread_id、随机串、用户 id）也一样。用户已经在账本的 (user_id, idempotency_key) 里。

    课程、备注去掉首尾空格，None 和空串都收成 ""。
    设备明细按 equipment_id、quantity 排序，两条设备对调顺序仍然是同一次创建。
    """
    return {
        "lab_id": lab_id,
        "date": date.strip(),
        "start_time": start_time.strip(),
        "end_time": end_time.strip(),
        "purpose": purpose,
        "people_count": people_count,
        "course": (course or "").strip(),
        "remark": (remark or "").strip(),
        "items": sorted(
            (
                {
                    "equipment_id": row["equipment_id"],
                    "quantity": row["quantity"],
                }
                for row in items
            ),
            key=lambda row: (row["equipment_id"], row["quantity"]),
        ),
    }


def build_idempotency_key(operation: str, payload: dict[str, Any]) -> str:
    """把已经规范化的参数收成请求头 Idempotency-Key。后端原样存进账本的 idempotency_key。

    这个函数不写账本。字典的去空格、排序在 canonical_create_payload 里已经做完。
    这里只做两步，保证同一组参数永远得到同一把钥匙，进程重启之后也不变：

    1. 压成一行 JSON。sort_keys=True 固定字段名顺序，separators=(",", ":") 去掉空格。
    2. 前面加上操作名再做 SHA-256：sha256("create:" + 那一行 JSON)，得到 64 位小写十六进制。

    人数从 2 改成 3，JSON 变了，钥匙就变了，后端会当成一次新的创建。

    账本里还有一列 request_hash，那是后端自己用 sha256(JSON) 算的，前面没有 "create:"。
    两列不是同一个值。钥匙用来认「同一次确认」，request_hash 用来核对这把钥匙没有被配上另一组参数。
    """
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(f"{operation}:{canonical}".encode("utf-8")).hexdigest()


# 取消、签到、签退成功时后端 data 为空，状态机已经把行改掉了。
# 后置状态由这次操作本身确定，对齐 reservation_status.py，不再回查一次本人预约。
# 元组是 (status, status_text, next_action)。
WRITE_POST_STATE = {
    "reservation_cancel": (
        3,
        "已取消",
        "无需到场；需要时重新预约",
    ),
    "reservation_check_in": (
        5,
        "使用中",
        "正在使用；结束前记得签退",
    ),
    "reservation_check_out": (
        6,
        "已完成",
        "本次预约结束，无待办",
    ),
}


def write_projection(operation: str, reservation_id: int) -> dict[str, Any]:
    """把一次成功的取消、签到或签退收成工具返回给调用方的四个字段。"""
    status, status_text, next_action = WRITE_POST_STATE[operation]
    return {
        "reservation_id": reservation_id,
        "status": status,
        "status_text": status_text,
        "next_action": next_action,
    }


"""
结果未知时按操作告诉调用方下一步去查什么。错误码仍是 WRITE_RESULT_UNKNOWN。
模型看到 WRITE_RESULT_UNKNOWN 和「请先查询我的预约」或「请先查询该预约当前状态」，就知道这次不能再写一次，要先去查。
现在这四个写工具还没挂到 Agent 上，直调脚本看到的也是同一句。
"""
_WRITE_UNKNOWN_MESSAGE = {
    "reservation_create": "创建预约的结果未知，请先查询我的预约",
    "reservation_cancel": "取消结果未知，请先查询该预约当前状态",
    "reservation_check_in": "签到结果未知，请先查询该预约当前状态",
    "reservation_check_out": "签退结果未知，请先查询该预约当前状态",
}


def rewrite_write_unknown(exc: ToolError, operation: str) -> ToolError:
    """只改写 WRITE_RESULT_UNKNOWN 的文案。业务拒绝和幂等错误原样抛出。

    http_base 不知道这次是创建还是取消，统一文案是「写请求结果未知」。
    工具层换成「请先查询我的预约」或「请先查询该预约当前状态」。
    AUTH_REQUIRED、INVALID_ARGUMENT、BUSINESS_ERROR、IDEMPOTENCY_* 都不是这段 JSON，保持原样。
    """
    try:
        payload = json.loads(str(exc))
    except (TypeError, ValueError):
        return exc
    if not isinstance(payload, dict):
        return exc
    if payload.get("error_code") != "WRITE_RESULT_UNKNOWN":
        return exc
    return ToolError(
        json.dumps(
            {
                "error_code": "WRITE_RESULT_UNKNOWN",
                "message": _WRITE_UNKNOWN_MESSAGE[operation],
            },
            ensure_ascii=False,
        )
    )
