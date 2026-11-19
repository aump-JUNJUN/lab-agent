"""Step 0：探针打印 astream_events 元数据（不含正文/token）。

用法（需 MCP :9100 + 有效 token + LLM）：
  set LAB_TEST_TOKEN=...
  python scripts/probe_agent_events.py
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import httpx

from app.utils.datetime_utils import today_str
from harness_engineering.agent.main_agent import create_main_agent
from harness_engineering.agent.schema import LabContext


API_BASE = os.getenv("LAB_API_BASE_URL", "http://127.0.0.1:8000").rstrip("/")


async def _resolve(token: str) -> LabContext:
    async with httpx.AsyncClient(base_url=API_BASE, timeout=20) as client:
        resp = await client.get(
            "/api/user/me", headers={"Authorization": f"Bearer {token}"}
        )
        resp.raise_for_status()
        user = resp.json()["data"]
    return LabContext(
        user_id=int(user["id"]),
        username=str(user["username"]),
        name=str(user.get("name") or user["username"]),
        role=str(user["role"]),
        today=today_str(),
    )


async def main() -> int:
    token = os.getenv("LAB_TEST_TOKEN", "").strip()
    if not token:
        print("FAIL: set LAB_TEST_TOKEN")
        return 1
    ctx = await _resolve(token)
    agent = await create_main_agent(ctx, token)
    inputs = {
        "messages": [
            {"role": "user", "content": "今天有哪些实验室开放？"}
        ]
    }
    # LangChain 也接受 dict messages；与 HumanMessage 等价路径由框架转换
    from langchain_core.messages import HumanMessage

    inputs = {"messages": [HumanMessage(content="今天有哪些实验室开放？")]}
    print("event\tname\tnode\tns\thas_tool")
    async for event in agent.astream_events(inputs, version="v2"):
        kind = event.get("event")
        if kind not in {
            "on_tool_start",
            "on_tool_end",
            "on_chat_model_stream",
            "on_chain_end",
        }:
            continue
        meta = event.get("metadata") or {}
        ns = meta.get("langgraph_checkpoint_ns") or ""
        node = meta.get("langgraph_node") or ""
        name = event.get("name") or ""
        print(f"{kind}\t{name}\t{node}\t{ns}\t{bool(name)}")
    print("PASS: probe finished")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
