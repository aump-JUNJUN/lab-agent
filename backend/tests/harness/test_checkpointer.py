"""L2.3 checkpointer：开关、单例、重启后仍能读到中断。"""

from __future__ import annotations

import asyncio
from typing import Annotated, TypedDict

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command, interrupt

from app.config import settings
from harness_engineering.api_view import checkpointer as cp


def _run(coro):
    return asyncio.run(coro)


def _config(key: str) -> dict:
    return {"configurable": {"thread_id": key}}


class _State(TypedDict):
    messages: Annotated[list, add_messages]
    count: int


def _node(state: _State):
    decision = interrupt({"question": "ok?"})
    return {
        "messages": [AIMessage(content=str(decision))],
        "count": state.get("count", 0) + 1,
    }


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


def _use_sqlite(tmp_path, *, enabled=True, write=False, backend="sqlite"):
    settings.LAB_AGENT_WRITE_ENABLED = write
    settings.LAB_AGENT_CHECKPOINTER_ENABLED = enabled
    settings.LAB_AGENT_CHECKPOINTER_BACKEND = backend
    settings.LAB_AGENT_CHECKPOINTER_PATH = str(tmp_path / "checkpoints.sqlite")


def _reset_flags():
    settings.LAB_AGENT_WRITE_ENABLED = False
    settings.LAB_AGENT_CHECKPOINTER_ENABLED = None
    settings.LAB_AGENT_CHECKPOINTER_BACKEND = "sqlite"
    settings.LAB_AGENT_CHECKPOINTER_PATH = "data/agent/checkpoints.sqlite"
    cp.reset_checkpointer_for_tests()


def test_disabled_returns_none(tmp_path):
    _use_sqlite(tmp_path, enabled=False)

    async def body():
        await cp.init_checkpointer()
        try:
            assert cp.get_checkpointer() is None
        finally:
            await cp.close_checkpointer()

    try:
        _run(body())
    finally:
        _reset_flags()


def test_init_creates_file_and_reinit_is_same_saver(tmp_path):
    _use_sqlite(tmp_path)

    async def body():
        await cp.init_checkpointer()
        try:
            saver = cp.get_checkpointer()
            assert saver is not None
            assert (tmp_path / "checkpoints.sqlite").exists()
            await cp.init_checkpointer()
            assert cp.get_checkpointer() is saver
            await cp.close_checkpointer()
            await cp.close_checkpointer()
        finally:
            await cp.close_checkpointer()

    try:
        _run(body())
    finally:
        _reset_flags()


def test_init_failure_and_bad_backend(tmp_path, monkeypatch):
    _use_sqlite(tmp_path)

    async def broken():
        import aiosqlite

        async def boom(*_args, **_kwargs):
            raise OSError("disk")

        monkeypatch.setattr(aiosqlite, "connect", boom)
        await cp.init_checkpointer()
        with pytest.raises(cp.CheckpointUnavailable) as exc:
            cp.get_checkpointer()
        assert exc.value.code == "CHECKPOINTER_UNAVAILABLE"
        await cp.close_checkpointer()
        cp.reset_checkpointer_for_tests()

    try:
        _run(broken())
    finally:
        _reset_flags()

    _use_sqlite(tmp_path, backend="postgres")

    async def bad_backend():
        await cp.init_checkpointer()
        with pytest.raises(cp.CheckpointUnavailable):
            cp.get_checkpointer()
        await cp.close_checkpointer()

    try:
        _run(bad_backend())
    finally:
        _reset_flags()


def test_write_enabled_without_checkpointer(tmp_path):
    _use_sqlite(tmp_path, enabled=False, write=True)

    async def body():
        await cp.init_checkpointer()
        with pytest.raises(cp.CheckpointUnavailable):
            cp.get_checkpointer()
        await cp.close_checkpointer()

    try:
        _run(body())
    finally:
        _reset_flags()


def test_key_rules_and_nested_directory(tmp_path):
    assert cp.checkpoint_key_for(1, "t1") == "1:t1"
    assert cp.checkpoint_key_for(2, "t1") == "2:t1"
    with pytest.raises(ValueError):
        cp.checkpoint_key_for(True, "t1")
    with pytest.raises(ValueError):
        cp.checkpoint_key_for(1, "bad id")

    nested = tmp_path / "a" / "b"
    settings.LAB_AGENT_WRITE_ENABLED = False
    settings.LAB_AGENT_CHECKPOINTER_ENABLED = True
    settings.LAB_AGENT_CHECKPOINTER_BACKEND = "sqlite"
    settings.LAB_AGENT_CHECKPOINTER_PATH = str(nested / "checkpoints.sqlite")

    async def body():
        await cp.init_checkpointer()
        try:
            assert cp.get_checkpointer() is not None
            assert (nested / "checkpoints.sqlite").exists()
        finally:
            await cp.close_checkpointer()

    try:
        _run(body())
    finally:
        _reset_flags()


def test_interrupt_survives_restart_and_delete(tmp_path):
    """R1–R4、R6、R7：暂停落盘，关连接再打开仍在暂停，resume 只执行一次。"""
    _use_sqlite(tmp_path)

    async def body():
        await cp.init_checkpointer()
        try:
            saver = cp.get_checkpointer()
            graph = _compile(saver)
            key = "1:t-restart"
            config = _config(key)
            paused = await _drive(
                graph,
                {"messages": [HumanMessage(content="hi")], "count": 0},
                config,
            )
            assert paused.next
            assert paused.values.get("count", 0) == 0

            missing = await graph.aget_state(_config("1:missing"))
            assert not missing.values

            await cp.close_checkpointer()
            await cp.init_checkpointer()
            saver = cp.get_checkpointer()
            graph = _compile(saver)
            again = await graph.aget_state(config)
            assert again.next

            resumed = await _drive(graph, Command(resume="ok"), config)
            assert resumed.values.get("count") == 1
            assert not resumed.next

            try:
                await _drive(graph, Command(resume="ok"), config)
            except Exception:
                pass
            done = await graph.aget_state(config)
            assert done.values.get("count") == 1

            await cp.delete_thread(key)
            assert await saver.aget_tuple(config) is None
        finally:
            await cp.close_checkpointer()

    try:
        _run(body())
    finally:
        _reset_flags()
