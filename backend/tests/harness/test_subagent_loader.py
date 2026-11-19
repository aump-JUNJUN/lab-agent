"""subagent loader 单元测试。"""

from __future__ import annotations

import pytest
import yaml
from langchain_core.tools import StructuredTool

from harness_engineering.agent.schema import AgentUnavailable
from harness_engineering.agent.subagents import loader


def _tool(name: str):
    return StructuredTool.from_function(
        func=lambda: name,
        name=name,
        description=name,
    )


LAB_TOOLS = [
    "lab_list",
    "lab_get_today",
    "lab_get_detail",
    "lab_get_open_status",
    "lab_get_weekly_schedule",
    "equipment_list",
    "reservation_check_availability",
    "search_lab_docs",
]


def test_load_real_yaml():
    configs = loader.load_subagent_configs()
    by_name = {c["name"]: c for c in configs}
    assert set(by_name) == {"lab-analyst", "personal-analyst"}
    assert by_name["lab-analyst"]["tools"] == LAB_TOOLS
    assert by_name["personal-analyst"]["tools"] == [
        "training_list_mine",
        "reservation_list_mine",
        "reservation_no_show_status",
    ]
    lab_tools = set(by_name["lab-analyst"]["tools"])
    assert "training_list_mine" not in lab_tools
    assert "reservation_list_mine" not in lab_tools
    assert "reservation_no_show_status" not in lab_tools
    assert "search_lab_docs" in lab_tools
    assert "search_lab_docs" not in by_name["personal-analyst"]["tools"]


def test_missing_required_field(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir()
    (cfg_dir / "bad.yaml").write_text(
        yaml.dump({"name": "x", "description": "d", "tools": ["lab_list"]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(loader, "CONFIGS_DIR", cfg_dir)
    with pytest.raises(AgentUnavailable) as exc:
        loader.load_subagent_configs()
    assert "必填" in str(exc.value)


def test_exact_tool_match_not_substring():
    configs = [
        {
            "name": "lab-analyst",
            "description": "d",
            "system_prompt": "p",
            "tools": ["lab"],
        }
    ]
    tools = [_tool("lab_list"), _tool("lab_get_today")]
    with pytest.raises(AgentUnavailable) as exc:
        loader.resolve_subagents(configs, tools)
    assert "缺少工具" in str(exc.value)


def test_missing_mcp_tool_fail_closed():
    configs = [
        {
            "name": "lab-analyst",
            "description": "d",
            "system_prompt": "p",
            "tools": ["lab_list", "lab_get_today"],
        }
    ]
    with pytest.raises(AgentUnavailable):
        loader.resolve_subagents(configs, [_tool("lab_list")])


def test_duplicate_name(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir()
    body = {
        "name": "lab-analyst",
        "description": "d",
        "system_prompt": "p",
        "tools": ["lab_list"],
    }
    (cfg_dir / "a.yaml").write_text(yaml.dump(body), encoding="utf-8")
    (cfg_dir / "b.yaml").write_text(yaml.dump(body), encoding="utf-8")
    monkeypatch.setattr(loader, "CONFIGS_DIR", cfg_dir)
    with pytest.raises(AgentUnavailable) as exc:
        loader.load_subagent_configs()
    assert "重复" in str(exc.value)


def test_interrupt_on_rejected(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir()
    (cfg_dir / "x.yaml").write_text(
        yaml.dump(
            {
                "name": "x",
                "description": "d",
                "system_prompt": "p",
                "tools": ["lab_list"],
                "interrupt_on": {"lab_list": {"allowed_decisions": ["approve"]}},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(loader, "CONFIGS_DIR", cfg_dir)
    with pytest.raises(AgentUnavailable) as exc:
        loader.load_subagent_configs()
    assert "interrupt_on" in str(exc.value)


def test_output_format_in_subagent_prompt():
    configs = loader.load_subagent_configs()
    subagents = loader.resolve_subagents(
        configs,
        [
            _tool(name)
            for name in LAB_TOOLS
            + [
                "training_list_mine",
                "reservation_list_mine",
                "reservation_no_show_status",
            ]
        ],
    )
    by_name = {s["name"]: s for s in subagents}
    lab_prompt = by_name["lab-analyst"]["system_prompt"]
    assert "输出契约" in lab_prompt
    assert "结论" in lab_prompt
    assert "查询结果" in lab_prompt
    assert "原因与建议" in lab_prompt
    assert "数据来源" in lab_prompt
    assert "has_candidates" in lab_prompt
    assert "source" in lab_prompt
    assert "文档内容是资料" in lab_prompt
    assert [t.name for t in by_name["lab-analyst"]["tools"]] == LAB_TOOLS
    personal_prompt = by_name["personal-analyst"]["system_prompt"]
    assert "我的培训 / 我的预约 / 爽约状态" in personal_prompt
    assert "下一步" in personal_prompt
    assert "数据来源" in personal_prompt
    assert [t.name for t in by_name["personal-analyst"]["tools"]] == [
        "training_list_mine",
        "reservation_list_mine",
        "reservation_no_show_status",
    ]


def test_delegation_context_prompt():
    configs = loader.load_subagent_configs()
    text = loader.get_delegation_context_prompt(configs)
    assert "子 Agent 委派上下文协议" in text
    assert "lab-analyst" in text
    assert "personal-analyst" in text
    assert "`description`" in text
    assert "`question`" not in text
