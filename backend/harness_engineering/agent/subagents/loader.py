"""YAML 子 Agent 加载：精确工具名匹配 + 输出/委派契约。

相对 ERP「非法配置跳过 / 工具名子串匹配」，L0 一律 fail closed：
缺字段、重名、缺工具、非空 interrupt_on → AgentUnavailable。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from langchain.agents.middleware import (
    ModelCallLimitMiddleware,
    ToolCallLimitMiddleware,
)
from langchain_core.tools import BaseTool

from ..config import SUBAGENT_MAX_MODEL_CALLS, SUBAGENT_MAX_TOOL_CALLS
from ..schema import AgentUnavailable

# configs/*.yaml，例如 lab_analyst.yaml
CONFIGS_DIR = Path(__file__).parent / "configs"
REQUIRED_FIELDS = ("name", "description", "system_prompt", "tools")


def _validate_subagent_config(config: dict[str, Any]) -> None:
    """校验必填字段；L0 不允许 interrupt_on（HITL 留给更后面的层）。"""
    missing = [f for f in REQUIRED_FIELDS if f not in config or not config[f]]
    if missing:
        raise AgentUnavailable("AGENT_NOT_READY", f"子 Agent 配置缺少必填字段：{missing}")
    if not isinstance(config["tools"], list) or not all(
        isinstance(t, str) and t for t in config["tools"]
    ):
        raise AgentUnavailable("AGENT_NOT_READY", "子 Agent tools 必须是非空字符串列表")
    interrupt_on = config.get("interrupt_on")
    if interrupt_on:
        raise AgentUnavailable("AGENT_NOT_READY", "L0 不支持 interrupt_on")


def _get_output_format(config: dict[str, Any]) -> dict[str, Any] | None:
    """读取 output_format（顶层，或嵌在 context_protocol 里）。"""
    output_format = config.get("output_format")  # 子agent向主agent返回的内容格式
    if isinstance(output_format, dict):
        return output_format
    protocol = config.get("context_protocol") # 主agent向子agent调度时要求的相关内容，需要传递给子agent
    if isinstance(protocol, dict):
        nested = protocol.get("output_format")  # 防止写的地方不同，我们取最外层的output_format（只关心这个）
        if isinstance(nested, dict):
            return nested
    return None


def build_output_contract_prompt(config: dict[str, Any]) -> str:
    """把 YAML 的 sections 转成追加到子 Agent system_prompt 的「输出契约」段落。

    L0 只做提示词约束，不做 RubricMiddleware 强制校验。

    告诉子模型输出要是什么格式的相关内容情况
    """
    output_format = _get_output_format(config)
    if not output_format:
        return ""
    sections = output_format.get("sections") or []
    if not isinstance(sections, list) or not sections:
        return ""
    if not all(isinstance(s, str) for s in sections):
        raise AgentUnavailable("AGENT_NOT_READY", "output_format.sections 必须是字符串列表")

    lines = [
        "\n\n## 输出契约",
        "你的最终回答必须包含以下部分：",
    ]
    for i, section in enumerate(sections, 1):
        lines.append(f"{i}. {section}")
    return "\n".join(lines)


def load_subagent_configs() -> list[dict[str, Any]]:
    """
    扫描 configs/*.yaml；任一文件非法或重名则整体失败。
    一个YAML文件就对应一个子agent的配置，所以需要扫描所有YAML文件，并加载成一个列表，每个元素是一个字典，字典的key是YAML文件的名称，value是YAML文件的内容。
    """
    configs: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    yaml_files = sorted(CONFIGS_DIR.glob("*.yaml"))
    if not yaml_files:
        raise AgentUnavailable("AGENT_NOT_READY", "未找到子 Agent YAML 配置")

    for yaml_file in yaml_files:
        try:
            with open(yaml_file, encoding="utf-8") as f:
                config = yaml.safe_load(f)
        except Exception as exc:
            raise AgentUnavailable(
                "AGENT_NOT_READY", f"无法解析子 Agent 配置：{yaml_file.name}"
            ) from exc

        if not isinstance(config, dict):
            raise AgentUnavailable(
                "AGENT_NOT_READY", f"子 Agent 配置必须是对象：{yaml_file.name}"
            )

        _validate_subagent_config(config)
        name = config["name"]
        if name in seen_names:
            raise AgentUnavailable("AGENT_NOT_READY", f"子 Agent 名字重复：{name}")
        seen_names.add(name)
        configs.append(config)

    return configs


def resolve_subagents(
    configs: list[dict[str, Any]],
    mcp_tools: list[BaseTool],
) -> list[dict[str, Any]]:
    """把 YAML 里的工具名精确映射成 MCP BaseTool，生成 create_deep_agent 用的 subagents。

    - 必须名字完全相等（不用 ERP 的子串匹配，避免误绑 lab_list_admin 等）；
    - YAML 写了但 MCP 没拉到 → AgentUnavailable；
    - 子 Agent 挂模型/工具调用上限，防止失败时狂重试。

    输入的参数：configs是所有子agent的配置列表，mcp_tools是所有MCP工具列表，config中有子agent包含工具的白名单
    """
    by_name = {tool.name: tool for tool in mcp_tools}
    subagents: list[dict[str, Any]] = []

    for config in configs:
        missing = [name for name in config["tools"] if name not in by_name]
        if missing:
            raise AgentUnavailable("AGENT_NOT_READY", f"子 Agent 缺少工具：{missing}")

        # dict.fromkeys：保序去重
        tools = [by_name[name] for name in dict.fromkeys(config["tools"])]
        system_prompt = config["system_prompt"] + build_output_contract_prompt(config)

        # 生成子agent的配置，用于create_deep_agent
        subagents.append(
            {
                "name": config["name"],
                "description": config["description"],
                "system_prompt": system_prompt,
                "tools": tools,
                "middleware": [
                    ModelCallLimitMiddleware(
                        run_limit=SUBAGENT_MAX_MODEL_CALLS,
                        exit_behavior="error",
                    ),
                    ToolCallLimitMiddleware(
                        run_limit=SUBAGENT_MAX_TOOL_CALLS,
                        exit_behavior="error",
                    ),
                ],
            }
        )

    return subagents


def get_delegation_context_prompt(configs: list[dict[str, Any]]) -> str:
    """
    根据 context_protocol 生成主 Agent 提示词片段：委派时要传哪些字段。
    子agent对主agent调度时要求的相关内容，需要传递给主agent，所以需要生成一个提示词片段。
    """
    sections: list[str] = []
    for config in configs:
        protocol = config.get("context_protocol")
        if not isinstance(protocol, dict):
            continue
        input_ctx = protocol.get("input_context") or []
        if not input_ctx:
            continue
        lines = [f"\n### 委派给 {config['name']} 时的上下文传递要求"]
        for field_def in input_ctx:
            if not isinstance(field_def, dict):
                continue
            field = field_def.get("field", "")
            desc = field_def.get("description", "")
            required = field_def.get("required", False)
            marker = "[必填]" if required else "[可选]"
            lines.append(f"- {marker} `{field}`: {desc}")
        sections.append("\n".join(lines))

    if not sections:
        return ""
    return "\n## 子 Agent 委派上下文协议\n" + "\n".join(sections)
