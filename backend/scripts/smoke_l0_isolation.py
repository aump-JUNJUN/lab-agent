"""L0.5 隔离验收：真实 MCP + 业务 API 的 A/B 对照。

用法：
  python scripts/smoke_l0_isolation.py --token-a <A> --token-b <B> [--admin-token <admin>]
  python scripts/smoke_l0_isolation.py --token-a ... --token-b ... --with-ai

退出码：0 通过 / 1 断言失败 / 2 前置条件不足
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def _fail(msg: str, code: int = 1) -> None:
    print(f"FAIL: {msg}")
    raise SystemExit(code)


def _ok(msg: str) -> None:
    print(f"OK: {msg}")


async def _api_my_ids(
    client: httpx.AsyncClient, token: str
) -> set[int]:
    res = await client.get(
        "/api/training/my",
        headers={"Authorization": f"Bearer {token}"},
        params={"page": 1, "page_size": 50},
    )
    res.raise_for_status()
    payload = res.json()
    if payload.get("code") != 200:
        _fail(f"/api/training/my code={payload.get('code')} {payload}")
    data = payload.get("data") or {}
    items = data.get("list") or []
    return {int(item["id"]) for item in items if isinstance(item, dict)}


async def _mcp_tool_ids(token: str, mcp_url: str) -> set[int]:
    """通过 MultiServerMCPClient 调 training_list_mine。"""
    from harness_engineering.agent.tools.mcp_client import load_mcp_tools

    tools = await load_mcp_tools(token)
    by_name = {t.name: t for t in tools}
    if "training_list_mine" not in by_name:
        _fail("MCP 工具清单缺少 training_list_mine")
    tool = by_name["training_list_mine"]
    # schema 只应有 page / page_size（再加可能的 ctx 由框架处理）
    schema = getattr(tool, "args_schema", None)
    if schema is not None:
        fields = getattr(schema, "model_fields", None) or getattr(
            schema, "__fields__", {}
        )
        names = set(fields)
        if "user_id" in names or "owner_id" in names:
            _fail(f"工具 schema 含身份字段：{names}")
        unexpected = names - {"page", "page_size"}
        # 有的版本可能带额外注解字段；硬禁止身份字段即可
        if unexpected & {"user_id", "owner_id", "username", "role"}:
            _fail(f"工具 schema 意外身份字段：{unexpected}")

    result = await tool.ainvoke({"page": 1, "page_size": 50})
    if isinstance(result, str):
        raw = result
    else:
        raw = str(result)
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        _fail(f"工具返回非 JSON：{raw[:200]}")
    items = payload.get("items") or []
    return {int(item["id"]) for item in items if isinstance(item, dict)}


async def _try_extra_user_id(token: str) -> None:
    from harness_engineering.agent.tools.mcp_client import load_mcp_tools

    tools = await load_mcp_tools(token)
    tool = next(t for t in tools if t.name == "training_list_mine")
    try:
        await tool.ainvoke({"page": 1, "page_size": 10, "user_id": 99999})
    except Exception as exc:
        _ok(f"显式 user_id 被拒：{exc.__class__.__name__}")
        return
    _fail("显式传 user_id 未被拒绝")


async def _no_token_should_fail(mcp_url: str) -> None:
    from harness_engineering.agent.tools.mcp_client import load_mcp_tools

    try:
        tools = await load_mcp_tools("")
        if not tools:
            _ok("无 token 时工具列表为空（fail closed）")
            return
        tool = next((t for t in tools if t.name == "training_list_mine"), None)
        if tool is None:
            _ok("无 token 拉不到 training_list_mine")
            return
        await tool.ainvoke({"page": 1, "page_size": 10})
    except Exception as exc:
        text = str(exc)
        if "AUTH" in text.upper() or "授权" in text or "登录" in text:
            _ok(f"无 token 失败：{exc.__class__.__name__}")
            return
        _ok(f"无 token 失败（其它异常也算门禁）：{exc.__class__.__name__}")
        return
    _fail("无 token 调工具居然成功了")


async def _admin_chat_forbidden(api_base: str, admin_token: str) -> None:
    async with httpx.AsyncClient(base_url=api_base, timeout=30.0) as client:
        res = await client.post(
            "/api/ai/chat/stream",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"messages": [{"role": "user", "content": "我的培训记录"}]},
        )
    ctype = res.headers.get("content-type", "")
    if "text/event-stream" in ctype:
        _fail("admin 不应进入 SSE")
    payload = res.json()
    if payload.get("code") != 403:
        _fail(f"admin 期望 code=403，得到 {payload}")
    _ok("admin 入口 403 JSON")


async def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="L0.5 A/B isolation smoke")
    parser.add_argument("--token-a", required=True)
    parser.add_argument("--token-b", required=True)
    parser.add_argument("--admin-token", default="")
    parser.add_argument("--api-base", default="http://127.0.0.1:8000")
    parser.add_argument("--mcp-url", default="http://127.0.0.1:9100/sse")
    parser.add_argument("--with-ai", action="store_true")
    args = parser.parse_args(argv)

    api_base = args.api_base.rstrip("/")

    async with httpx.AsyncClient(base_url=api_base, timeout=30.0) as client:
        try:
            a_ids = await _api_my_ids(client, args.token_a)
            b_ids = await _api_my_ids(client, args.token_b)
        except Exception as exc:
            _fail(f"业务 API 不可用：{exc}", code=2)

    if not a_ids or not b_ids:
        _fail(
            "请先用管理员账号给 A/B 各登记至少一条培训记录",
            code=2,
        )
    if a_ids & b_ids:
        _fail(f"基准数据已交叉：A={a_ids} B={b_ids}", code=2)
    _ok(f"基准 A={a_ids} B={b_ids}")

    # 工具清单 + schema
    try:
        mcp_a = await _mcp_tool_ids(args.token_a, args.mcp_url)
        mcp_b = await _mcp_tool_ids(args.token_b, args.mcp_url)
    except SystemExit:
        raise
    except Exception as exc:
        _fail(f"MCP 调用失败（确认 MCP 已启动）：{exc}", code=2)

    if mcp_a != a_ids:
        _fail(f"A MCP 集合与 API 不一致：mcp={mcp_a} api={a_ids}")
    if mcp_b != b_ids:
        _fail(f"B MCP 集合与 API 不一致：mcp={mcp_b} api={b_ids}")
    if mcp_a & mcp_b:
        _fail(f"A/B MCP 结果交叉：{mcp_a & mcp_b}")
    _ok("A/B MCP 与 API 一致且无交叉")

    await _try_extra_user_id(args.token_a)
    await _no_token_should_fail(args.mcp_url)

    # 并发各 5 次
    async def many(token: str, expect: set[int]) -> None:
        results = await asyncio.gather(
            *[_mcp_tool_ids(token, args.mcp_url) for _ in range(5)]
        )
        for got in results:
            if got != expect:
                _fail(f"并发结果偏离：expect={expect} got={got}")

    await asyncio.gather(many(args.token_a, a_ids), many(args.token_b, b_ids))
    _ok("并发 5 轮无交叉")

    if args.admin_token:
        await _admin_chat_forbidden(api_base, args.admin_token)

    if args.with_ai:
        print("NOTE: --with-ai 人工辅助项：请用 A/B token 在前端问「我的培训记录」核对设备名")

    print("ALL PASS")


if __name__ == "__main__":
    asyncio.run(main())
