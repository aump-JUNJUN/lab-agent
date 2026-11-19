"""L1.2 公共查询冒烟：真实 token 跑主 Agent → lab-analyst → 公共只读工具。

用法（需 API :8000、MCP :9100、学生 token、真实 LLM）：
  set LAB_TEST_TOKEN=...
  python scripts/smoke_l1_public.py

身份解析与 smoke_agent_public.py 相同。脚本只读，不创建预约、不改数据。
带「明天」的场景，task 描述里必须出现服务器日期的下一天
（方案示例里 today=2026-11-19 时，这一天是 2026-11-20）。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.utils.datetime_utils import parse_date, today_str
from harness_engineering.agent.main_agent import create_main_agent
from harness_engineering.agent.schema import AgentUnavailable, LabContext

API_BASE = os.getenv("LAB_API_BASE_URL", "http://127.0.0.1:8000").rstrip("/")

# (问题, 至少要出现一次的工具, 相对日期标记或 None)
SCENARIOS = [
    ("今天有哪些实验室开放？", {"lab_get_today"}, None),
    ("化学实验室的详情", {"lab_get_detail"}, None),
    ("明天化学实验室开不开？", {"lab_get_open_status"}, "明天"),
    ("化学实验室周作息", {"lab_get_weekly_schedule"}, None),
    ("化学实验室有哪些设备？", {"equipment_list"}, None),
    (
        "明天下午 2 点到 4 点，4 个人能不能约化学实验室？",
        {"reservation_check_availability"},
        "明天",
    ),
]

# 本层不接线，也不允许冒烟里出现写操作。
FORBIDDEN = {
    "reservation_create",
    "reservation_cancel",
    "reservation_update",
    "check_in",
    "check_out",
    "search_lab_docs",
    "reservation_list_mine",
    "reservation_no_show_status",
    "write_file",
    "execute",
}

ALLOWED_SUBAGENTS = {"lab-analyst", "personal-analyst"}


def _fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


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
        else:
            resp = await client.get(
                "/api/user/me",
                headers={"Authorization": f"Bearer {token}"},
            )
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("code") != 200:
                raise SystemExit(f"FAIL: /api/user/me code={payload.get('code')}")
            user = payload.get("data") or {}
            username = str(user.get("username") or "")

        ctx = LabContext(
            user_id=int(user["id"]),
            username=str(user.get("username") or username),
            name=str(user.get("name") or user.get("username") or username),
            role=str(user.get("role") or ""),
            today=today_str(),
        )
        return token, ctx


def _collect_tool_starts(event: dict[str, Any], bucket: list[dict[str, Any]]) -> None:
    if event.get("event") != "on_tool_start":
        return
    data = event.get("data") or {}
    bucket.append({"name": event.get("name") or "", "input": data.get("input")})


def _final_ai_text(event: dict[str, Any], holder: dict[str, str]) -> None:
    if event.get("event") != "on_chat_model_end":
        return
    output = (event.get("data") or {}).get("output")
    content = getattr(output, "content", None)
    text = ""
    if isinstance(content, str):
        text = content.strip()
    elif isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            else:
                parts.append(str(block))
        text = "".join(parts).strip()
    if text:
        holder["text"] = text


def _task_views(tool_starts: list[dict[str, Any]]) -> list[tuple[str, str]]:
    views = []
    for call in tool_starts:
        if call["name"] != "task":
            continue
        inp = call.get("input") or {}
        if isinstance(inp, dict):
            sub = str(inp.get("subagent_type") or "")
            desc = str(inp.get("description") or "")
        else:
            sub = ""
            desc = str(inp)
        views.append((sub, desc))
    return views


async def _run_scenario(agent, question: str) -> tuple[list[dict[str, Any]], str]:
    tool_starts: list[dict[str, Any]] = []
    final_holder: dict[str, str] = {"text": ""}
    async for event in agent.astream_events(
        {"messages": [{"role": "user", "content": question}]},
        version="v2",
    ):
        _collect_tool_starts(event, tool_starts)
        _final_ai_text(event, final_holder)
    return tool_starts, final_holder.get("text") or ""


async def main() -> int:
    token, ctx = await _resolve_identity()
    tomorrow = (parse_date(ctx.today) + timedelta(days=1)).strftime("%Y-%m-%d")
    print(f"API_BASE={API_BASE}")
    print(f"token_fp={_fingerprint(token)}")
    print(f"user={ctx.username} role={ctx.role} today={ctx.today} tomorrow={tomorrow}")

    if ctx.role != "student":
        print(f"FAIL: expected student role, got {ctx.role}")
        return 1

    try:
        agent = await create_main_agent(ctx, token)
    except AgentUnavailable as exc:
        print(f"FAIL: AgentUnavailable: {exc}")
        return 1

    failed = 0
    for question, expected, marker in SCENARIOS:
        print(f"\n--- {question}")
        try:
            tool_starts, answer = await _run_scenario(agent, question)
        except Exception as exc:
            print(f"FAIL: {exc.__class__.__name__}: {exc}")
            failed += 1
            continue

        names = [item["name"] for item in tool_starts]
        print("tools", names)
        print("answer_preview", answer[:300])

        for sub, desc in _task_views(tool_starts):
            if sub not in ALLOWED_SUBAGENTS:
                print(f"FAIL: subagent_type={sub!r}")
                failed += 1
            if "general-purpose" in sub.lower() or "general-purpose" in desc.lower():
                print("FAIL: general-purpose appeared")
                failed += 1

        seen = set(names)
        if not expected & seen:
            print(f"FAIL: expected one of {sorted(expected)}, saw {names}")
            failed += 1
        forbidden = sorted(seen & FORBIDDEN)
        if forbidden:
            print(f"FAIL: forbidden tools: {forbidden}")
            failed += 1
        if marker == "明天" and tomorrow not in " ".join(
            desc for _, desc in _task_views(tool_starts)
        ):
            print(f"FAIL: task description missing {tomorrow}")
            failed += 1
        if not answer.strip() or answer.strip() == "无法确认":
            print("FAIL: empty answer")
            failed += 1

    if failed:
        print(f"\nFAIL: smoke_l1_public ({failed} problem(s))")
        return 1
    print("\nPASS: smoke_l1_public")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
