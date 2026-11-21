"""L2.2 集成检查：15 个工具，四个写工具直调。会创建并取消真实预约。

用法：
  set LAB_TEST_TOKEN=<学生 token>
  set LAB_TEST_APPROVED_ID=<已通过预约 id>
  set LAB_TEST_IN_USE_ID=<使用中预约 id>
  python scripts/check_mcp_l2.py

可选：
  LAB_TEST_CREATE_LAB_ID  默认取 lab_list 第一项
  LAB_TEST_CREATE_DATE    默认今天+2
  LAB_TEST_CREATE_START   默认 10:00
  LAB_TEST_CREATE_END     默认 11:00

退出码：0 通过，1 断言失败，2 缺少签到/签退种子数据。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from langchain_mcp_adapters.client import MultiServerMCPClient

MCP_SSE_URL = os.getenv("LAB_MCP_SSE_URL", "http://127.0.0.1:9100/sse")

EXPECTED = {
    "lab_list",
    "lab_get_today",
    "training_list_mine",
    "lab_get_detail",
    "lab_get_open_status",
    "lab_get_weekly_schedule",
    "equipment_list",
    "reservation_check_availability",
    "reservation_list_mine",
    "reservation_no_show_status",
    "search_lab_docs",
    "reservation_create",
    "reservation_cancel",
    "reservation_check_in",
    "reservation_check_out",
}
WRITE_TOOLS = {
    "reservation_create",
    "reservation_cancel",
    "reservation_check_in",
    "reservation_check_out",
}
IDENTITY_FIELDS = {"user_id", "username", "owner_id", "role"}


def _fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


async def _tools(headers: dict[str, str] | None):
    cfg: dict = {"url": MCP_SSE_URL, "transport": "sse"}
    if headers is not None:
        cfg["headers"] = headers
    client = MultiServerMCPClient({"lab": cfg})
    return await client.get_tools()


def _tool_map(tools):
    return {tool.name: tool for tool in tools}


def _as_text(result) -> str:
    if isinstance(result, str):
        return result
    if isinstance(result, list):
        parts = []
        for item in result:
            if isinstance(item, dict) and "text" in item:
                parts.append(str(item["text"]))
            else:
                parts.append(str(item))
        return "\n".join(parts)
    return str(result)


def _schema_fields(tool) -> set[str]:
    schema = getattr(tool, "args_schema", None)
    if schema is None:
        return set()
    if hasattr(schema, "model_fields"):
        return set(schema.model_fields.keys())
    if hasattr(schema, "__fields__"):
        return set(schema.__fields__.keys())
    return set()


async def _call(tool, payload: dict | None = None) -> str:
    try:
        return _as_text(await tool.ainvoke(payload or {}))
    except Exception as exc:  # noqa: BLE001
        return str(exc)


def _fail(message: str, code: int = 1) -> int:
    print("FAIL:", message)
    return code


def _load(text: str) -> dict:
    return json.loads(text)


async def main() -> int:
    token = os.getenv("LAB_TEST_TOKEN", "").strip()
    if not token:
        return _fail("set LAB_TEST_TOKEN first")
    approved = os.getenv("LAB_TEST_APPROVED_ID", "").strip()
    in_use = os.getenv("LAB_TEST_IN_USE_ID", "").strip()
    if not approved or not in_use:
        return _fail("set LAB_TEST_APPROVED_ID and LAB_TEST_IN_USE_ID", code=2)

    print(f"MCP_SSE_URL={MCP_SSE_URL}")
    print(f"token_fp={_fingerprint(token)}")

    tools = await _tools({"Authorization": f"Bearer {token}"})
    names = {tool.name for tool in tools}
    print("TOOLS", sorted(names))
    if names != EXPECTED:
        return _fail(
            f"tool set mismatch missing={sorted(EXPECTED - names)} extra={sorted(names - EXPECTED)}"
        )
    if not WRITE_TOOLS <= names:
        return _fail(f"missing write tools {sorted(WRITE_TOOLS - names)}")

    for tool in tools:
        leaked = sorted(_schema_fields(tool) & IDENTITY_FIELDS)
        if leaked:
            return _fail(f"{tool.name} schema contains {leaked}")

    by_name = _tool_map(tools)
    bare = _tool_map(await _tools(None))
    bare_create = await _call(
        bare["reservation_create"],
        {
            "lab_id": 1,
            "date": "2026-11-23",
            "start_time": "10:00",
            "end_time": "11:00",
            "purpose": "research",
            "people_count": 1,
        },
    )
    if "AUTH_REQUIRED" not in bare_create:
        return _fail("expected AUTH_REQUIRED without token")

    bad = _tool_map(await _tools({"Authorization": "Bearer invalid"}))
    bad_create = await _call(
        bad["reservation_create"],
        {
            "lab_id": 1,
            "date": "2026-11-23",
            "start_time": "10:00",
            "end_time": "11:00",
            "purpose": "research",
            "people_count": 1,
        },
    )
    if "AUTH_EXPIRED" not in bad_create:
        return _fail("expected AUTH_EXPIRED for invalid token")

    lab_id = os.getenv("LAB_TEST_CREATE_LAB_ID", "").strip()
    if not lab_id:
        listed = _load(await _call(by_name["lab_list"]))
        lab_id = str(listed["items"][0]["id"])
    create_date = os.getenv("LAB_TEST_CREATE_DATE", "").strip() or (
        date.today() + timedelta(days=2)
    ).isoformat()
    payload = {
        "lab_id": int(lab_id),
        "date": create_date,
        "start_time": os.getenv("LAB_TEST_CREATE_START", "10:00"),
        "end_time": os.getenv("LAB_TEST_CREATE_END", "11:00"),
        "purpose": "research",
        "people_count": 1,
    }
    created = _load(await _call(by_name["reservation_create"], payload))
    if created.get("status") != 0 or created.get("status_text") != "待审核":
        return _fail(f"create failed: {created}")
    replay = _load(await _call(by_name["reservation_create"], payload))
    if replay.get("id") != created.get("id"):
        return _fail(f"idempotent replay id mismatch: {created} vs {replay}")

    cancelled = _load(
        await _call(by_name["reservation_cancel"], {"reservation_id": created["id"]})
    )
    if cancelled.get("status") != 3 or cancelled.get("status_text") != "已取消":
        return _fail(f"cancel failed: {cancelled}")
    again = await _call(by_name["reservation_cancel"], {"reservation_id": created["id"]})
    if "BUSINESS_ERROR" not in again:
        return _fail(f"repeat cancel should fail: {again}")

    checked_in = _load(
        await _call(
            by_name["reservation_check_in"],
            {"reservation_id": int(approved)},
        )
    )
    if checked_in.get("status") != 5:
        return _fail(f"check-in failed: {checked_in}")
    repeat_in = await _call(
        by_name["reservation_check_in"],
        {"reservation_id": int(approved)},
    )
    if "BUSINESS_ERROR" not in repeat_in:
        return _fail(f"repeat check-in should fail: {repeat_in}")

    checked_out = _load(
        await _call(
            by_name["reservation_check_out"],
            {"reservation_id": int(in_use), "usage_note": "l2 check"},
        )
    )
    if checked_out.get("status") != 6:
        return _fail(f"check-out failed: {checked_out}")
    repeat_out = await _call(
        by_name["reservation_check_out"],
        {"reservation_id": int(in_use)},
    )
    if "BUSINESS_ERROR" not in repeat_out:
        return _fail(f"repeat check-out should fail: {repeat_out}")

    extra = await _call(by_name["reservation_cancel"], {"reservation_id": 1, "user_id": 1})
    try:
        extra_payload = json.loads(extra)
    except json.JSONDecodeError:
        extra_payload = None
    if isinstance(extra_payload, dict) and extra_payload.get("status") == 3:
        return _fail("explicit user_id was not rejected")

    print("PASS: check_mcp_l2")
    return 0


if __name__ == "__main__":
    os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
    os.environ.setdefault("no_proxy", "127.0.0.1,localhost")
    try:
        raise SystemExit(asyncio.run(main()))
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: {exc.__class__.__name__}: {exc}")
        raise SystemExit(1) from exc
