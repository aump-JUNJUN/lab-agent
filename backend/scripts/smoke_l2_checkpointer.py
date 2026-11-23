"""L2.3 saver 冒烟：不接 LLM、不接 MCP。

在 backend 目录运行：

    set LAB_AGENT_CHECKPOINTER_ENABLED=true
    set LAB_AGENT_CHECKPOINTER_PATH=data/agent/smoke_checkpoints.sqlite
    python -m scripts.smoke_l2_checkpointer
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Annotated, TypedDict

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command, interrupt

from app.config import BASE_DIR, settings
from harness_engineering.api_view.checkpointer import (
    checkpoint_key_for,
    close_checkpointer,
    delete_thread,
    get_checkpointer,
    init_checkpointer,
    reset_checkpointer_for_tests,
)


class _State(TypedDict):
    messages: Annotated[list, add_messages]
    count: int


def _node(state: _State):
    decision = interrupt({"question": "ok?"})
    return {
        "messages": [AIMessage(content=str(decision))],
        "count": state.get("count", 0) + 1,
    }


def _fail(message: str) -> None:
    print(f"FAIL {message}")
    raise SystemExit(1)


def _compile(saver):
    builder = StateGraph(_State)
    builder.add_node("step", _node)
    builder.add_edge(START, "step")
    builder.add_edge("step", END)
    return builder.compile(checkpointer=saver)


async def _drive(graph, payload, config):
    async for _ in graph.astream(payload, config, stream_mode="values"):
        pass
    return await graph.aget_state(config)


async def main() -> None:
    path = Path(settings.LAB_AGENT_CHECKPOINTER_PATH)
    if not path.is_absolute():
        path = BASE_DIR / path
    if path.name == "checkpoints.sqlite":
        path = BASE_DIR / "data" / "agent" / "smoke_checkpoints.sqlite"
    settings.LAB_AGENT_CHECKPOINTER_ENABLED = True
    settings.LAB_AGENT_CHECKPOINTER_BACKEND = "sqlite"
    settings.LAB_AGENT_CHECKPOINTER_PATH = str(path)
    if path.exists():
        path.unlink()

    await init_checkpointer()
    try:
        saver = get_checkpointer()
        if saver is None:
            _fail("init")
        print(f"PASS init: path={path}")
        print("PASS setup: saver ready")

        graph = _compile(saver)
        key = checkpoint_key_for(1, "smoke")
        other = checkpoint_key_for(2, "smoke")
        config = {"configurable": {"thread_id": key}}
        paused = await _drive(
            graph,
            {"messages": [HumanMessage(content="ping")], "count": 0},
            config,
        )
        if not paused.next:
            _fail("interrupt")
        print(f"PASS interrupt: next={paused.next}")

        await close_checkpointer()
        await init_checkpointer()
        saver = get_checkpointer()
        graph = _compile(saver)
        again = await graph.aget_state(config)
        if not again.next:
            _fail("restart")
        print("PASS restart: same key still interrupted")

        resumed = await _drive(graph, Command(resume="ok"), config)
        if resumed.values.get("count") != 1:
            _fail("resume")
        print("PASS resume: count=1")

        other_state = await graph.aget_state({"configurable": {"thread_id": other}})
        if other_state.values:
            _fail("isolation")
        print("PASS isolation: A/B separate")

        await delete_thread(key)
        if await saver.aget_tuple(config) is not None:
            _fail("delete")
        print("PASS delete: thread gone")
    finally:
        await close_checkpointer()
        reset_checkpointer_for_tests()


if __name__ == "__main__":
    asyncio.run(main())
