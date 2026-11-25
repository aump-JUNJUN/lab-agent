"""L2.4 装配护栏：clerk 只在写开关打开时出现，HTTP 写通道默认关闭。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from langchain_core.tools import StructuredTool

from app.config import settings
from harness_engineering.agent import main_agent
from harness_engineering.agent.harness import LabGuardMiddleware
from harness_engineering.agent.memory.prompts import build_main_system_prompt
from harness_engineering.agent.schema import AgentUnavailable, LabContext
from harness_engineering.agent.tool_contract import KNOWN_MCP_TOOLS, WRITE_TOOLS
from harness_engineering.api_view.checkpointer import CheckpointUnavailable


def _run(coro):
    return asyncio.run(coro)


def _tool(name: str):
    return StructuredTool.from_function(func=lambda: name, name=name, description=name)


def _student() -> LabContext:
    return LabContext(
        user_id=1,
        username="student1",
        name="同学甲",
        role="student",
        today="2026-11-19",
    )


def _wire(monkeypatch, captured, names):
    async def ok(_token):
        return [_tool(name) for name in names]

    def fake_create(**kwargs):
        captured.clear()
        captured.update(kwargs)
        return SimpleNamespace()

    monkeypatch.setattr(main_agent, "load_mcp_tools", ok)
    monkeypatch.setattr(main_agent, "create_deep_agent", fake_create)
    monkeypatch.setattr(main_agent, "configure_deepagents", lambda: None)
    monkeypatch.setattr(main_agent, "get_llm", lambda: SimpleNamespace(model_name="mock"))
    monkeypatch.setattr(main_agent, "load_rubric", lambda *, write_enabled=False: None)


def test_write_off_has_no_clerk(monkeypatch):
    settings.LAB_AGENT_WRITE_ENABLED = False
    captured = {}
    _wire(monkeypatch, captured, [name for name in KNOWN_MCP_TOOLS if name not in WRITE_TOOLS])
    _run(main_agent.create_main_agent(_student(), "tok"))
    names = {s["name"] for s in captured["subagents"]}
    assert names == {"lab-analyst", "personal-analyst"}
    assert captured["tools"] == []
    assert "reservation-clerk" not in captured["system_prompt"]
    assert "当前只读" in captured["system_prompt"]


def test_write_on_mounts_clerk(monkeypatch):
    settings.LAB_AGENT_WRITE_ENABLED = True
    captured = {}
    _wire(monkeypatch, captured, sorted(KNOWN_MCP_TOOLS))
    try:
        _run(main_agent.create_main_agent(_student(), "tok", checkpointer=object()))
    finally:
        settings.LAB_AGENT_WRITE_ENABLED = False
    by_name = {s["name"]: s for s in captured["subagents"]}
    assert "reservation-clerk" in by_name
    assert captured["tools"] == []
    assert set(by_name["reservation-clerk"]["interrupt_on"]) == set(WRITE_TOOLS)
    mounted = {t.name for t in by_name["lab-analyst"]["tools"]}
    assert mounted.isdisjoint(WRITE_TOOLS)
    assert "reservation-clerk" in captured["system_prompt"]
    assert "当前只读" not in captured["system_prompt"]
    guard = next(m for m in captured["middleware"] if isinstance(m, LabGuardMiddleware))
    assert WRITE_TOOLS <= guard._allowed_tools


def test_readonly_subagent_cannot_hold_write_tool(monkeypatch):
    settings.LAB_AGENT_WRITE_ENABLED = False
    configs = main_agent.load_subagent_configs(write_enabled=False)
    lab = next(c for c in configs if c["name"] == "lab-analyst")
    lab["tools"] = list(lab["tools"]) + ["reservation_create"]

    async def ok(_token):
        return [_tool(name) for name in sorted(KNOWN_MCP_TOOLS)]

    monkeypatch.setattr(
        main_agent, "load_subagent_configs", lambda write_enabled=False: configs
    )
    monkeypatch.setattr(main_agent, "load_mcp_tools", ok)
    with pytest.raises(AgentUnavailable) as exc:
        _run(main_agent.create_main_agent(_student(), "tok"))
    assert exc.value.code == "AGENT_NOT_READY"


def test_write_on_missing_write_tools(monkeypatch):
    settings.LAB_AGENT_WRITE_ENABLED = True

    async def ok(_token):
        return [
            _tool(name) for name in KNOWN_MCP_TOOLS if name not in WRITE_TOOLS
        ]

    monkeypatch.setattr(main_agent, "load_mcp_tools", ok)
    try:
        with pytest.raises(AgentUnavailable) as exc:
            _run(main_agent.create_main_agent(_student(), "tok", checkpointer=object()))
    finally:
        settings.LAB_AGENT_WRITE_ENABLED = False
    assert "缺少写工具" in str(exc.value)


def test_write_on_without_checkpointer():
    settings.LAB_AGENT_WRITE_ENABLED = True
    try:
        with pytest.raises(CheckpointUnavailable):
            _run(main_agent.create_main_agent(_student(), "tok"))
    finally:
        settings.LAB_AGENT_WRITE_ENABLED = False


def test_write_off_rejects_loaded_clerk(monkeypatch):
    settings.LAB_AGENT_WRITE_ENABLED = False
    configs = main_agent.load_subagent_configs(write_enabled=True)

    async def ok(_token):
        return [_tool(name) for name in sorted(KNOWN_MCP_TOOLS)]

    monkeypatch.setattr(
        main_agent, "load_subagent_configs", lambda write_enabled=False: configs
    )
    monkeypatch.setattr(main_agent, "load_mcp_tools", ok)
    with pytest.raises(AgentUnavailable) as exc:
        _run(main_agent.create_main_agent(_student(), "tok"))
    assert exc.value.code == "AGENT_NOT_READY"


def test_prompt_contract_switches_with_write_flag():
    ctx = _student()
    readonly = build_main_system_prompt(ctx, write_enabled=False)
    writable = build_main_system_prompt(ctx, write_enabled=True)
    assert "不承诺办理" in readonly
    assert "reservation-clerk" not in readonly
    assert "reservation-clerk" in writable
    assert "帮我签到" in writable
    assert "当前只读" not in writable
    assert "传入 user_id" not in writable
