"""L0.3 smoke：真实 token 跑通主 Agent → lab-analyst → MCP 工具。

用法：
  set LAB_TEST_TOKEN=...
  python scripts/smoke_agent_public.py

  或：
  set LAB_SMOKE_USERNAME=student1
  set LAB_SMOKE_PASSWORD=...
  python scripts/smoke_agent_public.py
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.utils.datetime_utils import today_str
from harness_engineering.agent.main_agent import create_main_agent
from harness_engineering.agent.schema import AgentUnavailable, LabContext
from harness_engineering.agent.tools.mcp_client import load_mcp_tools

API_BASE = os.getenv("LAB_API_BASE_URL", "http://127.0.0.1:8000").rstrip("/")


def _fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def _as_text(result: Any) -> str:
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


async def _resolve_identity() -> tuple[str, LabContext]:
    token = os.getenv("LAB_TEST_TOKEN", "").strip()
    async with httpx.AsyncClient(base_url=API_BASE, timeout=20.0) as client:
        if not token:
            username = os.getenv("LAB_SMOKE_USERNAME", "").strip()
            password = os.getenv("LAB_SMOKE_PASSWORD", "").strip()
            if not username or not password:
                raise SystemExit(
                    "FAIL: set LAB_TEST_TOKEN or LAB_SMOKE_USERNAME/LAB_SMOKE_PASSWORD"
                )
            resp = await client.post(
                "/api/auth/login",
                json={"username": username, "password": password},
            )
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("code") != 200:
                raise SystemExit(f"FAIL: login code={payload.get('code')} {payload}")
            data = payload.get("data") or {}
            token = data.get("token") or ""
            user = data.get("user") or {}
            if not token:
                raise SystemExit("FAIL: login returned empty token")
            ctx = LabContext(
                user_id=int(user["id"]),
                username=str(user.get("username") or username),
                name=str(user.get("name") or user.get("username") or username),
                role=str(user.get("role") or ""),
                today=today_str(),
            )
            return token, ctx

        resp = await client.get(
            "/api/user/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("code") != 200:
            raise SystemExit(f"FAIL: /api/user/me code={payload.get('code')}")
        user = payload.get("data") or {}
        ctx = LabContext(
            user_id=int(user["id"]),
            username=str(user.get("username") or ""),
            name=str(user.get("name") or user.get("username") or ""),
            role=str(user.get("role") or ""),
            today=today_str(),
        )
        return token, ctx


async def _prefetch_lab_names(token: str) -> list[str]:
    tools = await load_mcp_tools(token)
    by_name = {t.name: t for t in tools}
    lab_list = by_name.get("lab_list")
    if lab_list is None:
        raise SystemExit("FAIL: lab_list tool missing for prefetch")
    raw = await lab_list.ainvoke({"page": 1, "page_size": 5, "status": 1})
    text = _as_text(raw)
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise SystemExit(f"FAIL: lab_list not JSON: {text[:200]}")
    items = data.get("items") or []
    names = [str(i.get("name")) for i in items if isinstance(i, dict) and i.get("name")]
    if not names:
        raise SystemExit("FAIL: prefetch got no lab names")
    return names


def _collect_tool_starts(event: dict[str, Any], bucket: list[dict[str, Any]]) -> None:
    if event.get("event") != "on_tool_start":
        return
    name = event.get("name") or ""
    data = event.get("data") or {}
    inp = data.get("input")
    bucket.append({"name": name, "input": inp})


def _final_ai_text(event: dict[str, Any], holder: dict[str, str]) -> None:
    if event.get("event") != "on_chat_model_end":
        return
    output = (event.get("data") or {}).get("output")
    content = getattr(output, "content", None)
    if isinstance(content, str) and content.strip():
        holder["text"] = content
    elif isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            else:
                parts.append(str(block))
        joined = "".join(parts).strip()
        if joined:
            holder["text"] = joined


async def main() -> int:
    token, ctx = await _resolve_identity()
    print(f"API_BASE={API_BASE}")
    print(f"token_fp={_fingerprint(token)}")
    print(f"user={ctx.username} role={ctx.role} id={ctx.user_id}")

    if ctx.role != "student":
        print(f"FAIL: expected student role, got {ctx.role}")
        return 1

    try:
        real_names = await _prefetch_lab_names(token)
        print("prefetch_names", real_names[:3])
        agent = await create_main_agent(ctx, token)
    except AgentUnavailable as exc:
        print(f"FAIL: AgentUnavailable: {exc}")
        return 1

    tool_starts: list[dict[str, Any]] = []
    final_holder: dict[str, str] = {"text": ""}
    question = "有哪些实验室？请列出名称。"

    try:
        async for event in agent.astream_events(
            {"messages": [{"role": "user", "content": question}]},
            version="v2",
        ):
            _collect_tool_starts(event, tool_starts)
            _final_ai_text(event, final_holder)
    except Exception as exc:
        print(f"FAIL: agent run error: {exc.__class__.__name__}: {exc}")
        return 1

    print("tool_starts", [(t["name"], t.get("input")) for t in tool_starts])
    answer = final_holder.get("text") or ""
    print("answer_preview", answer[:500])

    task_calls = [t for t in tool_starts if t["name"] == "task"]
    if not task_calls:
        print("WARN: no on_tool_start for task; will rely on answer + prefetch")
    else:
        for call in task_calls:
            inp = call.get("input") or {}
            if isinstance(inp, dict):
                sub = str(inp.get("subagent_type") or "")
                desc = str(inp.get("description") or "")
            else:
                sub = ""
                desc = str(inp)
            print(f"task → subagent_type={sub!r}")
            if sub and sub != "lab-analyst":
                print(f"FAIL: expected lab-analyst, got {sub}")
                return 1
            if "general-purpose" in desc.lower() or "general-purpose" in sub.lower():
                print("FAIL: general-purpose appeared in task")
                return 1

    business = [t for t in tool_starts if t["name"] in {"lab_list", "lab_get_today"}]
    if not business and not task_calls:
        print("FAIL: neither task nor lab tools observed")
        return 1
    if business:
        print("business_tools", [t["name"] for t in business])
    else:
        print("WARN: no nested lab_* tool events; checking answer contains real name")

    forbidden = {
        "reservation_create",
        "reservation_cancel",
        "write_file",
        "execute",
    }
    seen_forbidden = [t["name"] for t in tool_starts if t["name"] in forbidden]
    if seen_forbidden:
        print(f"FAIL: forbidden tools used: {seen_forbidden}")
        return 1

    if not any(name in answer for name in real_names):
        print(f"FAIL: answer missing real lab names {real_names}")
        return 1

    print("PASS: smoke_agent_public")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
