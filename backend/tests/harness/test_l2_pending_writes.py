"""真实 AsyncSqliteSaver.pending_writes ↔ load_pending_interrupt。不连 LLM/MCP。"""

from __future__ import annotations

import asyncio
from typing import Annotated, TypedDict

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command, interrupt

from app.config import settings
from harness_engineering.api_view import checkpointer as cp
from harness_engineering.api_view.interrupts import load_pending_interrupt


def _run(coro):
    return asyncio.run(coro)


class _State(TypedDict):
    messages: Annotated[list, add_messages]
    count: int


_CREATE = {
    "action_requests": [
        {
            "name": "reservation_create",
            "args": {
                "lab_id": 4,
                "date": "2026-11-25",
                "start_time": "14:00",
                "end_time": "16:00",
                "people_count": 4,
                "purpose": "research",
            },
        }
    ],
    "review_configs": [
        {
            "action_name": "reservation_create",
            "allowed_decisions": ["approve", "reject"],
        }
    ],
}


def _node(state: _State):
    decision = interrupt(_CREATE)
    return {
        "messages": [AIMessage(content=str(decision))],
        "count": state.get("count", 0) + 1,
    }


def _bad_node(state: _State):
    decision = interrupt({})
    return {
        "messages": [AIMessage(content=str(decision))],
        "count": state.get("count", 0) + 1,
    }


def _compile(saver, node=_node):
    builder = StateGraph(_State)
    builder.add_node("step", node)
    builder.add_edge(START, "step")
    builder.add_edge("step", END)
    return builder.compile(checkpointer=saver)


def _config(key: str) -> dict:
    return {"configurable": {"thread_id": key}}


async def _drive(graph, payload, config):
    async for _ in graph.astream(payload, config, stream_mode="values"):
        pass
    return await graph.aget_state(config)


def _use_sqlite(tmp_path):
    settings.LAB_AGENT_WRITE_ENABLED = True
    settings.LAB_AGENT_CHECKPOINTER_ENABLED = True
    settings.LAB_AGENT_CHECKPOINTER_BACKEND = "sqlite"
    settings.LAB_AGENT_CHECKPOINTER_PATH = str(tmp_path / "checkpoints.sqlite")


def _reset():
    settings.LAB_AGENT_WRITE_ENABLED = False
    settings.LAB_AGENT_CHECKPOINTER_ENABLED = None
    settings.LAB_AGENT_CHECKPOINTER_BACKEND = "sqlite"
    settings.LAB_AGENT_CHECKPOINTER_PATH = "data/agent/checkpoints.sqlite"
    cp.reset_checkpointer_for_tests()


def test_pending_writes_roundtrip(tmp_path):
    _use_sqlite(tmp_path)

    async def body():
        await cp.init_checkpointer()
        try:
            graph = _compile(cp.get_checkpointer())
            key = "9:pending-roundtrip"
            await _drive(
                graph,
                {"messages": [HumanMessage(content="约")], "count": 0},
                _config(key),
            )
            pending = await load_pending_interrupt(key)
            assert pending is not None
            assert pending.interrupt_type == "reservation_create"
            assert pending.allowed_decisions == ("approve", "reject")
            assert pending.created_at is not None
            snap = await _drive(
                graph,
                Command(resume={"decisions": [{"type": "approve"}]}),
                _config(key),
            )
            assert snap.values.get("count") == 1
        finally:
            await cp.close_checkpointer()

    try:
        _run(body())
    finally:
        _reset()


def test_pending_writes_restart(tmp_path):
    _use_sqlite(tmp_path)
    key = "9:pending-restart"

    async def pause():
        await cp.init_checkpointer()
        try:
            graph = _compile(cp.get_checkpointer())
            await _drive(
                graph,
                {"messages": [HumanMessage(content="约")], "count": 0},
                _config(key),
            )
            pending = await load_pending_interrupt(key)
            assert pending is not None
        finally:
            await cp.close_checkpointer()

    async def resume():
        await cp.init_checkpointer()
        try:
            pending = await load_pending_interrupt(key)
            assert pending is not None
            assert pending.interrupt_type == "reservation_create"
            graph = _compile(cp.get_checkpointer())
            snap = await _drive(
                graph,
                Command(resume={"decisions": [{"type": "approve"}]}),
                _config(key),
            )
            assert snap.values.get("count") == 1
        finally:
            await cp.close_checkpointer()

    try:
        _run(pause())
        _run(resume())
    finally:
        _reset()


def test_pending_writes_isolation(tmp_path):
    _use_sqlite(tmp_path)

    async def body():
        await cp.init_checkpointer()
        try:
            graph = _compile(cp.get_checkpointer())
            await _drive(
                graph,
                {"messages": [HumanMessage(content="约")], "count": 0},
                _config("1:thread-a"),
            )
            assert await load_pending_interrupt("1:thread-a") is not None
            assert await load_pending_interrupt("2:thread-a") is None
        finally:
            await cp.close_checkpointer()

    try:
        _run(body())
    finally:
        _reset()


def test_pending_writes_deleted_after_resume(tmp_path):
    _use_sqlite(tmp_path)

    async def body():
        await cp.init_checkpointer()
        try:
            graph = _compile(cp.get_checkpointer())
            key = "9:pending-delete"
            await _drive(
                graph,
                {"messages": [HumanMessage(content="约")], "count": 0},
                _config(key),
            )
            await _drive(
                graph,
                Command(resume={"decisions": [{"type": "approve"}]}),
                _config(key),
            )
            assert await load_pending_interrupt(key) is None
        finally:
            await cp.close_checkpointer()

    try:
        _run(body())
    finally:
        _reset()


def test_pending_writes_bad_payload_fail_closed(tmp_path):
    _use_sqlite(tmp_path)

    async def body():
        await cp.init_checkpointer()
        try:
            graph = _compile(cp.get_checkpointer(), node=_bad_node)
            key = "9:pending-bad"
            await _drive(
                graph,
                {"messages": [HumanMessage(content="约")], "count": 0},
                _config(key),
            )
            pending = await load_pending_interrupt(key)
            assert pending is not None
            assert pending.interrupt_type == "unknown"
            assert pending.allowed_decisions == ("reject",)
        finally:
            await cp.close_checkpointer()

    try:
        _run(body())
    finally:
        _reset()
