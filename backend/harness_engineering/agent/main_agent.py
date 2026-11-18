"""create_main_agent：主 Agent + lab-analyst / training-analyst 装配。"""

from __future__ import annotations

import logging

from deepagents import create_deep_agent
from deepagents.backends import StateBackend
from langchain.agents.middleware import (
    ModelCallLimitMiddleware,
    ToolCallLimitMiddleware,
)

from .config import (
    MAX_MODEL_CALLS,
    MAX_TOOL_CALLS,
    configure_deepagents,
    get_llm,
)
from .harness import LabGuardMiddleware, LabPhaseMiddleware
from .memory.prompts import MAIN_SYSTEM_PROMPT
from .schema import AgentUnavailable, LabContext
from .subagents.loader import (
    get_delegation_context_prompt,
    load_subagent_configs,
    resolve_subagents,
)
from .tools.mcp_client import load_mcp_tools

logger = logging.getLogger("lab_agent.agent")

# 公有/私有就是一种分类标签：哪些是公共只读、哪些是私有只读，方便检查「两类是否都齐、有没有杂物」。
# 公共只读：谁登录都能查的实验室目录/今日开放
PUBLIC_READ_TOOLS = frozenset({"lab_list", "lab_get_today"})
# 私有只读：只能查当前 JWT 对应用户自己的培训记录
PRIVATE_READ_TOOLS = frozenset({"training_list_mine"})
# 装配白名单：MCP 多出来的工具一律 fail closed
ALLOWED_READ_TOOLS = PUBLIC_READ_TOOLS | PRIVATE_READ_TOOLS


async def create_main_agent(ctx: LabContext, user_token: str):

    if ctx.role != "student":
        raise AgentUnavailable("AGENT_NOT_READY", "当前角色暂不支持智能助手")
    if not user_token.strip():
        raise AgentUnavailable("AUTH_REQUIRED", "缺少登录凭证")

    mcp_tools = await load_mcp_tools(user_token)
    if not mcp_tools:
        raise AgentUnavailable("AGENT_TOOLS_UNAVAILABLE", "业务工具暂不可用，请稍后重试")

    names = {tool.name for tool in mcp_tools}

    # 公共/私有都要齐；多出来的工具一律拒（部署顺序：先 MCP 再 API）
    missing = PUBLIC_READ_TOOLS - names
    missing_private = PRIVATE_READ_TOOLS - names
    extra = names - ALLOWED_READ_TOOLS
    if missing or missing_private:
        raise AgentUnavailable(
            "AGENT_NOT_READY",
            f"缺少必要工具：{sorted(missing | missing_private)}",
        )
    if extra:
        raise AgentUnavailable(
            "AGENT_NOT_READY",
            f"出现未授权工具：{sorted(extra)}",
        )

    configs = load_subagent_configs()
    if not configs:
        raise AgentUnavailable("AGENT_NOT_READY", "子 Agent 配置不可用")

    # YAML 精确匹配工具名；私有工具只会进 training-analyst
    subagents = resolve_subagents(configs, mcp_tools)

    system_prompt = MAIN_SYSTEM_PROMPT.format(
        display_name=ctx.name or ctx.username,
        role=ctx.role,
    ) + get_delegation_context_prompt(configs)

    configure_deepagents()

    try:
        return create_deep_agent(
            model=get_llm(),
            tools=[],  # 主 Agent 不持有业务工具，只委派
            system_prompt=system_prompt,
            middleware=[
                LabPhaseMiddleware(),
                LabGuardMiddleware(ctx, set(ALLOWED_READ_TOOLS)),   #当前白名单工具，打进审计日志中
                ModelCallLimitMiddleware(
                    run_limit=MAX_MODEL_CALLS,
                    exit_behavior="error",
                ),
                ToolCallLimitMiddleware(
                    run_limit=MAX_TOOL_CALLS,
                    exit_behavior="error",
                ),
            ],
            subagents=subagents,
            backend=StateBackend(),
            interrupt_on={},
            checkpointer=None,
            name="lab-main-agent",
        )
    except AgentUnavailable:
        raise
    except Exception as exc:
        logger.exception("create_main_agent failed")
        raise AgentUnavailable("AGENT_NOT_READY", "助手初始化失败") from exc


