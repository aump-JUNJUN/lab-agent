"""L0.2 集成检查：带学生 token 调公共实验室 MCP 工具。

用法：
  set LAB_TEST_TOKEN=...
  python scripts/check_mcp_public.py
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from langchain_mcp_adapters.client import MultiServerMCPClient

MCP_SSE_URL = os.getenv("LAB_MCP_SSE_URL", "http://127.0.0.1:9100/sse")


def _fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


async def _tools(headers: dict[str, str] | None):
    cfg: dict = {"url": MCP_SSE_URL, "transport": "sse"}
    if headers is not None:
        cfg["headers"] = headers
    client = MultiServerMCPClient({"lab": cfg})
    return await client.get_tools()


def _tool_map(tools):
    return {t.name: t for t in tools}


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


async def main() -> int:
    token = os.getenv("LAB_TEST_TOKEN", "").strip()
    if not token:
        print("FAIL: set LAB_TEST_TOKEN first")
        return 1

    print(f"MCP_SSE_URL={MCP_SSE_URL}")
    print(f"token_fp={_fingerprint(token)}")

    tools = await _tools({"Authorization": f"Bearer {token}"})
    names = sorted(t.name for t in tools)
    print("TOOLS", names)
    # L0.5 起允许私有工具并存；公共工具必须齐，禁止凭空多出的写工具
    required_public = {"lab_get_today", "lab_list"}
    allowed = required_public | {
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
    missing = sorted(required_public - set(names))
    extra = sorted(set(names) - allowed)
    if missing:
        print("FAIL: missing public tools", missing)
        return 1
    if extra:
        print("FAIL: unexpected tools", extra)
        return 1

    # schema: no user_id
    for tool in tools:
        schema = getattr(tool, "args_schema", None)
        fields = set()
        if schema is not None:
            if hasattr(schema, "model_fields"):
                fields = set(schema.model_fields.keys())
            elif hasattr(schema, "__fields__"):
                fields = set(schema.__fields__.keys())
        if "user_id" in fields or "owner_id" in fields:
            print("FAIL: schema contains user identity field", tool.name, fields)
            return 1

    by_name = _tool_map(tools)
    list_raw = _as_text(await by_name["lab_list"].ainvoke({}))
    print("lab_list_sample", list_raw[:300])
    list_payload = json.loads(list_raw)
    if "items" not in list_payload:
        print("FAIL: lab_list missing items")
        return 1

    today_raw = _as_text(await by_name["lab_get_today"].ainvoke({}))
    print("lab_get_today_sample", today_raw[:300])
    today_payload = json.loads(today_raw)
    for key in ("date", "open_labs", "closed_labs", "truncated"):
        if key not in today_payload:
            print("FAIL: lab_get_today missing", key)
            return 1

    # no token
    bare_tools = await _tools(None)
    bare = _tool_map(bare_tools)
    try:
        bare_result = _as_text(await bare["lab_list"].ainvoke({}))
    except Exception as exc:  # noqa: BLE001
        bare_result = str(exc)
    print("no_token", bare_result[:200])
    if "AUTH_REQUIRED" not in bare_result:
        print("FAIL: expected AUTH_REQUIRED without token")
        return 1

    # invalid token
    bad_tools = await _tools({"Authorization": "Bearer invalid"})
    bad = _tool_map(bad_tools)
    try:
        bad_result = _as_text(await bad["lab_list"].ainvoke({}))
    except Exception as exc:  # noqa: BLE001
        bad_result = str(exc)
    print("invalid_token", bad_result[:200])
    if "AUTH_EXPIRED" not in bad_result:
        print("FAIL: expected AUTH_EXPIRED for invalid token")
        return 1

    print("PASS: check_mcp_public")
    return 0


if __name__ == "__main__":
    os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
    os.environ.setdefault("no_proxy", "127.0.0.1,localhost")
    try:
        raise SystemExit(asyncio.run(main()))
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: {exc.__class__.__name__}: {exc}")
        raise SystemExit(1) from exc
