"""L2.4 clerk YAML 与 interrupt_on 校验。"""

from __future__ import annotations

import pytest
import yaml
from langchain_core.tools import StructuredTool

from harness_engineering.agent.schema import AgentUnavailable
from harness_engineering.agent.subagents import loader
from harness_engineering.agent.tool_contract import CLERK_TOOLS, WRITE_TOOLS


def _tool(name: str):
    return StructuredTool.from_function(func=lambda: name, name=name, description=name)


def _clerk_config(**overrides):
    config = {
        "name": "reservation-clerk",
        "description": "办理",
        "system_prompt": "办理",
        "tools": sorted(CLERK_TOOLS),
        "interrupt_on": {
            name: {"allowed_decisions": ["approve", "reject"]} for name in WRITE_TOOLS
        },
    }
    config.update(overrides)
    return config


def test_write_disabled_skips_real_clerk_yaml():
    configs = loader.load_subagent_configs(write_enabled=False)
    assert {c["name"] for c in configs} == {"lab-analyst", "personal-analyst"}


def test_write_enabled_loads_clerk_yaml():
    configs = loader.load_subagent_configs(write_enabled=True)
    by_name = {c["name"]: c for c in configs}
    assert set(by_name) == {"lab-analyst", "personal-analyst", "reservation-clerk"}
    assert set(by_name["reservation-clerk"]["tools"]) == set(CLERK_TOOLS)
    interrupt = by_name["reservation-clerk"]["interrupt_on"]
    assert set(interrupt) == set(WRITE_TOOLS)
    for rule in interrupt.values():
        assert set(rule["allowed_decisions"]) == {"approve", "reject"}


def test_non_clerk_interrupt_rejected(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir()
    (cfg_dir / "x.yaml").write_text(
        yaml.dump(
            {
                "name": "lab-analyst",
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
        loader.load_subagent_configs(write_enabled=True)
    assert "interrupt_on" in str(exc.value)


def test_interrupt_rules_fail_closed():
    tools = [_tool(name) for name in CLERK_TOOLS]

    missing_mount = _clerk_config()
    missing_mount["interrupt_on"] = {
        **missing_mount["interrupt_on"],
        "not_mounted": {"allowed_decisions": ["approve", "reject"]},
    }
    with pytest.raises(AgentUnavailable) as exc:
        loader.resolve_subagents([missing_mount], tools, write_enabled=True)
    assert "未挂载" in str(exc.value)

    readonly = _clerk_config()
    readonly["tools"] = sorted(CLERK_TOOLS | {"lab_get_today"})
    readonly["interrupt_on"] = {
        **readonly["interrupt_on"],
        "lab_get_today": {"allowed_decisions": ["approve", "reject"]},
    }
    with pytest.raises(AgentUnavailable) as exc:
        loader.resolve_subagents(
            [readonly],
            tools + [_tool("lab_get_today")],
            write_enabled=True,
        )
    assert "只能配写工具" in str(exc.value)

    empty = _clerk_config()
    empty["interrupt_on"]["reservation_create"] = {"allowed_decisions": []}
    with pytest.raises(AgentUnavailable) as exc:
        loader.resolve_subagents([empty], tools, write_enabled=True)
    assert "allowed_decisions" in str(exc.value)

    edited = _clerk_config()
    edited["interrupt_on"]["reservation_create"] = {
        "allowed_decisions": ["approve", "reject", "edit"]
    }
    with pytest.raises(AgentUnavailable) as exc:
        loader.resolve_subagents([edited], tools, write_enabled=True)
    assert "edit" in str(exc.value)

    short = _clerk_config()
    short["interrupt_on"].pop("reservation_check_out")
    with pytest.raises(AgentUnavailable) as exc:
        loader.resolve_subagents([short], tools, write_enabled=True)
    assert "reservation_check_out" in str(exc.value)


def test_broken_clerk_yaml_skipped_when_write_disabled(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir()
    (cfg_dir / "reservation_clerk.yaml").write_text(":\n  - [", encoding="utf-8")
    (cfg_dir / "lab.yaml").write_text(
        yaml.dump(
            {
                "name": "lab-analyst",
                "description": "d",
                "system_prompt": "p",
                "tools": ["lab_list"],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(loader, "CONFIGS_DIR", cfg_dir)
    configs = loader.load_subagent_configs(write_enabled=False)
    assert [c["name"] for c in configs] == ["lab-analyst"]


def test_broken_clerk_yaml_fails_when_write_enabled(tmp_path, monkeypatch):
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir()
    (cfg_dir / "reservation_clerk.yaml").write_text(":\n  - [", encoding="utf-8")
    monkeypatch.setattr(loader, "CONFIGS_DIR", cfg_dir)
    with pytest.raises(AgentUnavailable) as exc:
        loader.load_subagent_configs(write_enabled=True)
    assert "reservation_clerk.yaml" in str(exc.value)


def test_clerk_prompt_uses_hitl_card_not_text_confirmation():
    configs = loader.load_subagent_configs(write_enabled=True)
    cfg = next(c for c in configs if c["name"] == "reservation-clerk")
    prompt = cfg["system_prompt"]
    description = cfg["description"]

    # 旧口径不能回潮
    assert "学生确认前不得调用任何写工具" not in prompt
    assert "只在学生明确确认后" not in description
    assert "等待确认" not in description

    # 新契约在场
    assert "确认卡" in prompt
    assert "同一回合" in prompt
    assert "不调用写工具" in prompt  # 不可办段
