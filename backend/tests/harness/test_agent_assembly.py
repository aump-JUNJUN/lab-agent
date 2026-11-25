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


# 本层接线的 11 个。前 8 个进 lab-analyst，后 3 个进 personal-analyst。
WIRED = [
    "lab_list",
    "lab_get_today",
    "lab_get_detail",
    "lab_get_open_status",
    "lab_get_weekly_schedule",
    "equipment_list",
    "reservation_check_availability",
    "search_lab_docs",
    "training_list_mine",
    "reservation_list_mine",
    "reservation_no_show_status",
]

LAB_ANALYST_TOOLS = WIRED[:8]
PERSONAL_TOOLS = WIRED[8:]


def _student(today: str = "2026-11-19") -> LabContext:
    return LabContext(
        user_id=1,
        username="student1",
        name="同学甲",
        role="student",
        today=today,
    )


def _tools(names: list[str]):
    return [_tool(name) for name in names]


@pytest.fixture
def all_tools():
    """已接线的 11 个只读工具。"""
    return _tools(WIRED)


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


def test_unknown_tool_fail(monkeypatch):
    async def with_write(_token):
        return _tools(WIRED + ["reservation_update"])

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
        today="2026-11-19",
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
        assert "personal-analyst" in task_desc
        assert "general-purpose" not in task_desc.lower()


def test_subagent_tool_sets_split(monkeypatch, all_tools):
    """lab-analyst 只挂公共工具；personal-analyst 只挂 3 个私有工具。"""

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
    assert set(by_name) == {"lab-analyst", "personal-analyst"}
    assert [t.name for t in by_name["lab-analyst"]["tools"]] == LAB_ANALYST_TOOLS
    assert [t.name for t in by_name["personal-analyst"]["tools"]] == PERSONAL_TOOLS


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
    ctx = LabContext(user_id=1, username="a", name="a", role="admin", today="2026-11-19")
    mw = LabGuardMiddleware(ctx, {"lab_list"})
    with pytest.raises(AgentUnavailable):
        mw.before_agent({}, None)


def test_guard_middleware_student_ok():
    ctx = _student()
    mw = LabGuardMiddleware(ctx, {"lab_list", "lab_get_today"})
    assert mw.before_agent({}, None) is None


def _fake_create(captured: dict):
    def fake_create(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(ainvoke=None, nodes={})

    return fake_create


def _fake_llm():
    return SimpleNamespace(model_name="mock")


def test_all_known_tools_wired(monkeypatch):
    """11 个已知工具全部接线；知识库只挂在 lab-analyst。"""

    async def ok(_token):
        return _tools(WIRED)

    captured = {}
    monkeypatch.setattr(main_agent, "load_mcp_tools", ok)
    monkeypatch.setattr(main_agent, "create_deep_agent", _fake_create(captured))
    monkeypatch.setattr(main_agent, "configure_deepagents", lambda: None)
    monkeypatch.setattr(main_agent, "get_llm", _fake_llm)

    _run(main_agent.create_main_agent(_student(), "tok"))

    assert len(main_agent.PUBLIC_READ_TOOLS) == 8
    assert len(main_agent.ALLOWED_READ_TOOLS) == 11
    assert main_agent.DEFERRED_READ_TOOLS == set()
    assert len(main_agent.KNOWN_MCP_TOOLS) == 15
    assert main_agent.WRITE_TOOLS.isdisjoint(main_agent.ALLOWED_READ_TOOLS)
    by_name = {s["name"]: s for s in captured["subagents"]}
    assert [t.name for t in by_name["lab-analyst"]["tools"]] == LAB_ANALYST_TOOLS
    assert [t.name for t in by_name["personal-analyst"]["tools"]] == PERSONAL_TOOLS
    assert "search_lab_docs" in {t.name for t in by_name["lab-analyst"]["tools"]}
    assert "search_lab_docs" not in {
        t.name for t in by_name["personal-analyst"]["tools"]
    }


def test_write_tools_known_but_not_mounted(monkeypatch):
    """MCP 多出 4 个写工具时装配成功，子 Agent 仍只有 11 个只读。"""

    async def with_writes(_token):
        return _tools(WIRED + sorted(main_agent.WRITE_TOOLS))

    captured = {}
    monkeypatch.setattr(main_agent, "load_mcp_tools", with_writes)
    monkeypatch.setattr(main_agent, "create_deep_agent", _fake_create(captured))
    monkeypatch.setattr(main_agent, "configure_deepagents", lambda: None)
    monkeypatch.setattr(main_agent, "get_llm", _fake_llm)

    _run(main_agent.create_main_agent(_student(), "tok"))

    mounted = {
        tool.name
        for sub in captured["subagents"]
        for tool in sub["tools"]
    }
    assert mounted.isdisjoint(main_agent.WRITE_TOOLS)
    assert mounted == set(WIRED)


def test_yaml_missing_wired_tool_fail(monkeypatch):
    configs = main_agent.load_subagent_configs()
    assert configs[0]["name"] == "lab-analyst"
    configs[0]["tools"] = [
        name for name in configs[0]["tools"] if name != "equipment_list"
    ]

    async def wired(_token):
        return _tools(WIRED)

    monkeypatch.setattr(
        main_agent, "load_subagent_configs", lambda write_enabled=False: configs
    )
    monkeypatch.setattr(main_agent, "load_mcp_tools", wired)
    with pytest.raises(AgentUnavailable) as exc:
        _run(main_agent.create_main_agent(_student(), "tok"))
    assert "工具集不一致" in str(exc.value)
    assert "equipment_list" in str(exc.value)


def test_prompt_contains_server_date(monkeypatch):
    async def ok(_token):
        return _tools(WIRED)

    captured = {}
    monkeypatch.setattr(main_agent, "load_mcp_tools", ok)
    monkeypatch.setattr(main_agent, "create_deep_agent", _fake_create(captured))
    monkeypatch.setattr(main_agent, "configure_deepagents", lambda: None)
    monkeypatch.setattr(main_agent, "get_llm", _fake_llm)

    _run(main_agent.create_main_agent(_student(today="2026-11-19"), "tok"))

    prompt = captured["system_prompt"]
    assert "2026-11-19" in prompt
    assert "周四" in prompt
    assert "YYYY-MM-DD" in prompt
    assert "HH:MM" in prompt
    assert "lab-analyst" in prompt
    assert "personal-analyst" in prompt
    assert "training-analyst" not in prompt
    assert "reservation_check_availability" in prompt
    assert "我的预约" in prompt
    assert "search_lab_docs" in prompt
    assert "暂不支持" not in prompt


def test_missing_kb_tool_fail(monkeypatch):
    async def without_kb(_token):
        return _tools([name for name in WIRED if name != "search_lab_docs"])

    monkeypatch.setattr(main_agent, "load_mcp_tools", without_kb)
    with pytest.raises(AgentUnavailable) as exc:
        _run(main_agent.create_main_agent(_student(), "tok"))
    assert "search_lab_docs" in str(exc.value)


def test_yaml_missing_kb_tool_fail(monkeypatch):
    configs = main_agent.load_subagent_configs()
    lab = next(c for c in configs if c["name"] == "lab-analyst")
    lab["tools"] = [name for name in lab["tools"] if name != "search_lab_docs"]

    async def wired(_token):
        return _tools(WIRED)

    monkeypatch.setattr(
        main_agent, "load_subagent_configs", lambda write_enabled=False: configs
    )
    monkeypatch.setattr(main_agent, "load_mcp_tools", wired)
    with pytest.raises(AgentUnavailable) as exc:
        _run(main_agent.create_main_agent(_student(), "tok"))
    assert "工具集不一致" in str(exc.value)
    assert "search_lab_docs" in str(exc.value)


def test_private_tool_in_lab_analyst_fail(monkeypatch):
    """私有预约工具串进公共子 Agent 时，精确集合校验必须失败。"""
    configs = main_agent.load_subagent_configs()
    lab = next(c for c in configs if c["name"] == "lab-analyst")
    lab["tools"].append("reservation_list_mine")

    async def wired(_token):
        return _tools(WIRED)

    monkeypatch.setattr(
        main_agent, "load_subagent_configs", lambda write_enabled=False: configs
    )
    monkeypatch.setattr(main_agent, "load_mcp_tools", wired)
    with pytest.raises(AgentUnavailable) as exc:
        _run(main_agent.create_main_agent(_student(), "tok"))
    assert "工具集不一致" in str(exc.value)
    assert "reservation_list_mine" in str(exc.value)


def test_legacy_training_analyst_fail(monkeypatch):
    configs = main_agent.load_subagent_configs()
    configs.append(
        {
            "name": "training-analyst",
            "description": "旧配置",
            "system_prompt": "旧",
            "tools": ["training_list_mine"],
        }
    )

    async def wired(_token):
        return _tools(WIRED)

    monkeypatch.setattr(
        main_agent, "load_subagent_configs", lambda write_enabled=False: configs
    )
    monkeypatch.setattr(main_agent, "load_mcp_tools", wired)
    with pytest.raises(AgentUnavailable) as exc:
        _run(main_agent.create_main_agent(_student(), "tok"))
    assert "未授权子 Agent" in str(exc.value)


class _FakeRubricMiddleware:
    def __init__(self, *, model, max_iterations, tools, on_evaluation):
        self.model = model
        self.max_iterations = max_iterations
        self.tools = list(tools or [])
        self.on_evaluation = on_evaluation


def _wire_assembly(monkeypatch, captured):
    async def ok(_token):
        return _tools(WIRED)

    monkeypatch.setattr(main_agent, "load_mcp_tools", ok)
    monkeypatch.setattr(main_agent, "create_deep_agent", _fake_create(captured))
    monkeypatch.setattr(main_agent, "configure_deepagents", lambda: None)
    monkeypatch.setattr(main_agent, "get_llm", _fake_llm)
    monkeypatch.setattr(main_agent, "get_rubric_llm", lambda: SimpleNamespace(model_name="grader"))


def test_rubric_middleware_mounted_when_enabled(monkeypatch):
    captured = {}
    _wire_assembly(monkeypatch, captured)
    monkeypatch.setattr(
        main_agent, "load_rubric", lambda *, write_enabled=False: "- criterion"
    )
    monkeypatch.setattr(main_agent, "RubricMiddleware", _FakeRubricMiddleware)
    _run(main_agent.create_main_agent(_student(), "tok"))
    mounted = [m for m in captured["middleware"] if isinstance(m, _FakeRubricMiddleware)]
    assert len(mounted) == 1
    assert mounted[0].max_iterations == 1
    assert mounted[0].tools == []


def test_checkpointer_passed_to_deep_agent(monkeypatch):
    """默认不传 saver。显式传入的对象原样交给 create_deep_agent。"""
    captured = {}
    _wire_assembly(monkeypatch, captured)
    _run(main_agent.create_main_agent(_student(), "tok"))
    assert captured["checkpointer"] is None

    sentinel = object()
    _run(main_agent.create_main_agent(_student(), "tok", checkpointer=sentinel))
    assert captured["checkpointer"] is sentinel


def test_rubric_middleware_absent_when_disabled(monkeypatch):
    captured = {}
    _wire_assembly(monkeypatch, captured)
    monkeypatch.setattr(main_agent, "load_rubric", lambda *, write_enabled=False: None)
    monkeypatch.setattr(main_agent, "RubricMiddleware", _FakeRubricMiddleware)
    _run(main_agent.create_main_agent(_student(), "tok"))
    assert not any(isinstance(m, _FakeRubricMiddleware) for m in captured["middleware"])
    assert len(main_agent.ALLOWED_READ_TOOLS) == 11


def test_rubric_loader_receives_write_switch(monkeypatch):
    from app.config import settings

    captured = {}
    _wire_assembly(monkeypatch, captured)

    async def all_tools(_token):
        return _tools(WIRED + sorted(main_agent.WRITE_TOOLS))

    monkeypatch.setattr(main_agent, "load_mcp_tools", all_tools)

    seen = {}

    def fake_load(*, write_enabled=False):
        seen["write_enabled"] = write_enabled
        return "- criterion"

    monkeypatch.setattr(main_agent, "load_rubric", fake_load)
    monkeypatch.setattr(main_agent, "RubricMiddleware", _FakeRubricMiddleware)
    monkeypatch.setattr(settings, "LAB_AGENT_WRITE_ENABLED", True)
    _run(main_agent.create_main_agent(_student(), "tok", checkpointer=object()))
    assert seen["write_enabled"] is True


def test_rubric_loader_receives_write_off(monkeypatch):
    from app.config import settings

    captured = {}
    _wire_assembly(monkeypatch, captured)
    seen = {}

    def fake_load(*, write_enabled=False):
        seen["write_enabled"] = write_enabled
        return "- criterion"

    monkeypatch.setattr(main_agent, "load_rubric", fake_load)
    monkeypatch.setattr(main_agent, "RubricMiddleware", _FakeRubricMiddleware)
    monkeypatch.setattr(settings, "LAB_AGENT_WRITE_ENABLED", False)
    _run(main_agent.create_main_agent(_student(), "tok"))
    assert seen["write_enabled"] is False
