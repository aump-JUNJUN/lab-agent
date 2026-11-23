"""同一公开 thread_id，不同用户落到不同的 checkpoint。"""

from __future__ import annotations

import asyncio
from typing import Annotated, TypedDict

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command, interrupt

from app.config import settings
from harness_engineering.api_view import checkpointer as cp
from harness_engineering.api_view.checkpointer import checkpoint_key_for


def _run(coro):
    return asyncio.run(coro)


class _State(TypedDict):
    messages: Annotated[list, add_messages]
    count: int


def _node(state: _State):
    decision = interrupt({"question": "ok?"})
    return {
        "messages": [AIMessage(content=str(decision))],
        "count": state.get("count", 0) + 1,
    }


def test_same_public_thread_does_not_cross_users(tmp_path):
    settings.LAB_AGENT_WRITE_ENABLED = False
    settings.LAB_AGENT_CHECKPOINTER_ENABLED = True
    settings.LAB_AGENT_CHECKPOINTER_BACKEND = "sqlite"
    settings.LAB_AGENT_CHECKPOINTER_PATH = str(tmp_path / "checkpoints.sqlite")

    async def body():
        await cp.init_checkpointer()
        try:
            graph = StateGraph(_State)
            graph.add_node("step", _node)
            graph.add_edge(START, "step")
            graph.add_edge("step", END)
            compiled = graph.compile(checkpointer=cp.get_checkpointer())

            key_a = checkpoint_key_for(1, "t1")
            key_b = checkpoint_key_for(2, "t1")
            assert key_a == "1:t1"
            assert key_b == "2:t1"
            config_a = {"configurable": {"thread_id": key_a}}
            config_b = {"configurable": {"thread_id": key_b}}

            async for _ in compiled.astream(
                {"messages": [HumanMessage(content="only-a")], "count": 0},
                config_a,
                stream_mode="values",
            ):
                pass
            async for _ in compiled.astream(
                Command(resume="from-a"),
                config_a,
                stream_mode="values",
            ):
                pass
            state_b = await compiled.aget_state(config_b)
            state_a = await compiled.aget_state(config_a)
            assert not state_b.values
            assert state_a.values.get("count") == 1
            texts = [getattr(msg, "content", "") for msg in state_a.values["messages"]]
            assert "from-a" in texts
            assert all("from-a" not in str(getattr(msg, "content", "")) for msg in state_b.values.get("messages", []))
        finally:
            await cp.close_checkpointer()

    try:
        _run(body())
    finally:
        settings.LAB_AGENT_WRITE_ENABLED = False
        settings.LAB_AGENT_CHECKPOINTER_ENABLED = None
        settings.LAB_AGENT_CHECKPOINTER_BACKEND = "sqlite"
        settings.LAB_AGENT_CHECKPOINTER_PATH = "data/agent/checkpoints.sqlite"
        cp.reset_checkpointer_for_tests()
