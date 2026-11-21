"""L1.1 集成检查：11 个只读工具的签名和冒烟调用。

用法：
  set LAB_TEST_TOKEN=<学生 token>
  python scripts/check_mcp_l1.py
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

EXPECTED_READ = {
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
}
EXPECTED_WRITE = {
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


def _fail(message: str) -> int:
    print("FAIL:", message)
    return 1


async def main() -> int:
    token = os.getenv("LAB_TEST_TOKEN", "").strip()
    if not token:
        return _fail("set LAB_TEST_TOKEN first")

    print(f"MCP_SSE_URL={MCP_SSE_URL}")
    print(f"token_fp={_fingerprint(token)}")

    tools = await _tools({"Authorization": f"Bearer {token}"})
    names = {tool.name for tool in tools}
    print("TOOLS", sorted(names))
    missing = EXPECTED_READ - names
    extra = names - (EXPECTED_READ | EXPECTED_WRITE)
    if missing or extra:
        return _fail(
            f"tool set mismatch missing={sorted(missing)} extra={sorted(extra)}"
        )
    unexpected_write = (names - EXPECTED_READ) - EXPECTED_WRITE
    if unexpected_write:
        return _fail(f"unexpected write tools: {sorted(unexpected_write)}")

    for tool in tools:
        fields = _schema_fields(tool)
        leaked = sorted(fields & IDENTITY_FIELDS)
        if leaked:
            return _fail(f"{tool.name} schema contains {leaked}")

    by_name = _tool_map(tools)

    list_payload = json.loads(await _call(by_name["lab_list"]))
    if "items" not in list_payload or not list_payload["items"]:
        return _fail("lab_list missing items")
    lab_id = list_payload["items"][0]["id"]

    detail = json.loads(await _call(by_name["lab_get_detail"], {"lab_id": lab_id}))
    if "name" not in detail:
        return _fail("lab_get_detail missing name")

    today = date.today().isoformat()
    open_status = json.loads(
        await _call(by_name["lab_get_open_status"], {"lab_id": lab_id, "date": today})
    )
    if "is_open" not in open_status:
        return _fail("lab_get_open_status missing is_open")

    weekly = json.loads(await _call(by_name["lab_get_weekly_schedule"], {"lab_id": lab_id}))
    if len(weekly.get("days") or []) != 7:
        return _fail("lab_get_weekly_schedule days length is not 7")

    equipment = json.loads(await _call(by_name["equipment_list"]))
    if "items" not in equipment:
        return _fail("equipment_list missing items")

    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    availability = json.loads(
        await _call(
            by_name["reservation_check_availability"],
            {
                "date": tomorrow,
                "start_time": "10:00",
                "end_time": "11:00",
            },
        )
    )
    if "items" not in availability:
        return _fail("reservation_check_availability missing items")

    mine = json.loads(
        await _call(by_name["reservation_list_mine"], {"scope": "upcoming"})
    )
    if "by_status" not in mine or "items" not in mine:
        return _fail("reservation_list_mine missing by_status/items")

    no_show = json.loads(await _call(by_name["reservation_no_show_status"]))
    for key in ("count", "limit", "window_days", "window_start", "blocked", "remaining"):
        if key not in no_show:
            return _fail(f"reservation_no_show_status missing {key}")

    docs = json.loads(await _call(by_name["search_lab_docs"], {"query": "爽约几次不能预约"}))
    if "has_candidates" not in docs or "hits" not in docs:
        return _fail("search_lab_docs missing has_candidates/hits")

    bare = _tool_map(await _tools(None))
    for name in ("training_list_mine", "reservation_list_mine"):
        bare_result = await _call(bare[name])
        if "AUTH_REQUIRED" not in bare_result:
            return _fail(f"expected AUTH_REQUIRED without token on {name}")

    bad = _tool_map(await _tools({"Authorization": "Bearer invalid"}))
    bad_result = await _call(bad["lab_get_detail"], {"lab_id": lab_id})
    if "AUTH_EXPIRED" not in bad_result:
        return _fail("expected AUTH_EXPIRED for invalid token")

    extra = await _call(by_name["lab_list"], {"user_id": 1})
    try:
        extra_payload = json.loads(extra)
    except json.JSONDecodeError:
        extra_payload = None
    if isinstance(extra_payload, dict) and "items" in extra_payload:
        return _fail("explicit user_id was not rejected")

    print("PASS: check_mcp_l1")
    return 0


if __name__ == "__main__":
    os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
    os.environ.setdefault("no_proxy", "127.0.0.1,localhost")
    try:
        raise SystemExit(asyncio.run(main()))
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: {exc.__class__.__name__}: {exc}")
        raise SystemExit(1) from exc
