"""Spike 1: create_deep_agent can build, bind tools, and stream."""

from __future__ import annotations

import asyncio
import sys

from common import ensure_backend_path, load_settings, print_versions

ensure_backend_path()

from deepagents import create_deep_agent
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI


@tool
def echo(text: str) -> str:
    """Echo the input text."""
    return f"echo:{text}"


async def main() -> int:
    print("=== Spike 1: deepagents build + stream ===")
    print_versions()
    settings = load_settings()
    if not settings.LLM_API_KEY:
        print("FAIL: LLM_API_KEY is empty in backend/.env")
        return 1

    llm = ChatOpenAI(
        model=settings.LLM_MODEL,
        base_url=settings.LLM_BASE_URL,
        api_key=settings.LLM_API_KEY,
        temperature=0,
        max_tokens=256,
    )
    agent = create_deep_agent(
        model=llm,
        tools=[echo],
        system_prompt="You must call the echo tool exactly once with text='hello'.",
        name="spike-agent",
    )

    saw_text = False
    saw_tool_call = False
    async for chunk in agent.astream(
        {"messages": [{"role": "user", "content": "Call echo with hello"}]},
        stream_mode="messages",
    ):
        if isinstance(chunk, tuple) and len(chunk) >= 1:
            msg = chunk[0]
        else:
            msg = chunk
        content = getattr(msg, "content", "")
        print(type(msg).__name__, repr(content)[:120])
        if content:
            saw_text = True
        tool_calls = getattr(msg, "tool_calls", None)
        if tool_calls:
            saw_tool_call = True
            print("TOOL_CALLS", tool_calls)

    if not saw_tool_call:
        print("FAIL: no tool call observed")
        return 1
    if not saw_text:
        print("WARN: no AI text content observed (tool call alone may be OK)")
    print("PASS: deepagents build + stream + tool call")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: {exc.__class__.__name__}: {exc}")
        raise SystemExit(1) from exc
