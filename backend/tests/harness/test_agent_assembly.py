"""create_main_agent 装配单元测试（不连真实 MCP / LLM 网络）。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool

from harness_engineering.agent import main_agent
from harness_engineering.agent.harness import LabGuardMiddleware, LabPhaseMiddleware
from harness_engineering.agent.schema import AgentUnavailable, LabContext, Phase


def _run(coro):
    return asyncio.run(coro)


def _tool(name: str):
    return StructuredTool.from_function(
        func=lambda: name,
        name=name,
        description=name,
    )


def _student() -> LabContext:
    return LabContext(
        user_id=1,
        username="student1",
        name="同学甲",
        role="student",
    )


@pytest.fixture
def all_tools():
    """公共 + 私有只读工具（装配白名单全集）。"""
    return [
        _tool("lab_list"),
        _tool("lab_get_today"),
        _tool("training_list_mine"),
    ]


def test_empty_tools_fail(monkeypatch):
    async def empty(_token):
        return []

    monkeypatch.setattr(main_agent, "load_mcp_tools", empty)
    with pytest.raises(AgentUnavailable) as exc:
        _run(main_agent.create_main_agent(_student(), "tok"))
    assert "业务工具" in str(exc.value)


def test_missing_tool_fail(monkeypatch):
    async def only_list(_token):
        return [_tool("lab_list")]

    monkeypatch.setattr(main_agent, "load_mcp_tools", only_list)
    with pytest.raises(AgentUnavailable) as exc:
        _run(main_agent.create_main_agent(_student(), "tok"))
    assert "缺少必要工具" in str(exc.value)


def test_missing_private_tool_fail(monkeypatch):
    async def only_public(_token):
        return [_tool("lab_list"), _tool("lab_get_today")]

    monkeypatch.setattr(main_agent, "load_mcp_tools", only_public)
    with pytest.raises(AgentUnavailable) as exc:
        _run(main_agent.create_main_agent(_student(), "tok"))
    assert "缺少必要工具" in str(exc.value)
    assert "training_list_mine" in str(exc.value)


def test_extra_tool_fail(monkeypatch):
    async def with_write(_token):
        return [
            _tool("lab_list"),
            _tool("lab_get_today"),
            _tool("training_list_mine"),
            _tool("reservation_create"),
        ]

    monkeypatch.setattr(main_agent, "load_mcp_tools", with_write)
    with pytest.raises(AgentUnavailable) as exc:
        _run(main_agent.create_main_agent(_student(), "tok"))
    assert "未授权工具" in str(exc.value)


def test_admin_rejected():
    admin = LabContext(
        user_id=9,
        username="admin",
        name="管理员",
        role="admin",
    )
    with pytest.raises(AgentUnavailable) as exc:
        _run(main_agent.create_main_agent(admin, "tok"))
    assert "角色" in str(exc.value)


def test_empty_token_rejected():
    with pytest.raises(AgentUnavailable) as exc:
        _run(main_agent.create_main_agent(_student(), "  "))
    assert "凭证" in str(exc.value)


def test_assemble_student_ok(monkeypatch, all_tools):
    async def ok(_token):
        return all_tools

    monkeypatch.setattr(main_agent, "load_mcp_tools", ok)
    agent = _run(main_agent.create_main_agent(_student(), "tok"))
    assert agent is not None
    assert hasattr(agent, "ainvoke") or hasattr(agent, "invoke")

    # task 工具描述应包含两个子 Agent，且无 general-purpose
    task_desc = ""
    for _, node in getattr(agent, "nodes", {}).items():
        tools = getattr(getattr(node, "bound", None), "tools", None) or getattr(
            node, "tools", None
        )
        if not tools:
            continue
        for tool in tools:
            name = getattr(tool, "name", "")
            if name == "task":
                task_desc = getattr(tool, "description", "") or ""
                break
        if task_desc:
            break

    if task_desc:
        assert "lab-analyst" in task_desc
        assert "training-analyst" in task_desc
        assert "general-purpose" not in task_desc.lower()


def test_subagent_tool_sets_split(monkeypatch, all_tools):
    """lab-analyst 只挂公共工具；training-analyst 只挂私有工具。"""

    async def ok(_token):
        return all_tools

    captured = {}

    def fake_create(**kwargs):
        captured["subagents"] = kwargs.get("subagents")
        captured["tools"] = kwargs.get("tools")
        return SimpleNamespace(ainvoke=None, nodes={})

    monkeypatch.setattr(main_agent, "load_mcp_tools", ok)
    monkeypatch.setattr(main_agent, "create_deep_agent", fake_create)
    monkeypatch.setattr(main_agent, "configure_deepagents", lambda: None)
    monkeypatch.setattr(
        main_agent,
        "get_llm",
        lambda: SimpleNamespace(model_name="mock"),
    )

    _run(main_agent.create_main_agent(_student(), "tok"))
    assert captured["tools"] == []
    by_name = {sub["name"]: sub for sub in captured["subagents"]}
    assert set(by_name) == {"lab-analyst", "training-analyst"}
    assert [t.name for t in by_name["lab-analyst"]["tools"]] == [
        "lab_list",
        "lab_get_today",
    ]
    assert [t.name for t in by_name["training-analyst"]["tools"]] == [
        "training_list_mine"
    ]


def test_phase_middleware_hooks():
    mw = LabPhaseMiddleware()
    assert mw.before_agent({}, None) == {"phase": Phase.planning.value}
    assert mw.after_model({"messages": []}, None) is None
    msg = AIMessage(content="", tool_calls=[{"name": "task", "args": {}, "id": "1"}])
    assert mw.after_model({"messages": [msg]}, None) == {
        "phase": Phase.executing.value
    }
    assert mw.after_agent({}, None) == {"phase": Phase.result.value}


def test_guard_middleware_admin():
    ctx = LabContext(user_id=1, username="a", name="a", role="admin")
    mw = LabGuardMiddleware(ctx, {"lab_list"})
    with pytest.raises(AgentUnavailable):
        mw.before_agent({}, None)


def test_guard_middleware_student_ok():
    ctx = _student()
    mw = LabGuardMiddleware(ctx, {"lab_list", "lab_get_today"})
    assert mw.before_agent({}, None) is None
