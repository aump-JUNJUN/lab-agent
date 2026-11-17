"""create_main_agent：主 Agent + lab-analyst 装配。"""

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

REQUIRED_PUBLIC_TOOLS = frozenset({"lab_list", "lab_get_today"})


async def create_main_agent(ctx: LabContext, user_token: str):
    if ctx.role != "student":
        raise AgentUnavailable("当前角色暂不支持智能助手")
    if not user_token.strip():
        raise AgentUnavailable("缺少登录凭证")

    mcp_tools = await load_mcp_tools(user_token)
    if not mcp_tools:
        raise AgentUnavailable("业务工具暂不可用，请稍后重试")

    names = {tool.name for tool in mcp_tools}

    # 检查必要的公共工具是否存在
    missing = REQUIRED_PUBLIC_TOOLS - names
    extra = names - REQUIRED_PUBLIC_TOOLS
    if missing:
        raise AgentUnavailable(f"缺少必要工具：{sorted(missing)}")
    if extra:
        raise AgentUnavailable(f"出现未授权工具：{sorted(extra)}")

    configs = load_subagent_configs()
    if not configs:
        raise AgentUnavailable("子 Agent 配置不可用")

    subagents = resolve_subagents(configs, mcp_tools)

    system_prompt = MAIN_SYSTEM_PROMPT.format(
        display_name=ctx.name or ctx.username,
        role=ctx.role,
    ) + get_delegation_context_prompt(configs)

    configure_deepagents()

    try:
        return create_deep_agent(
            model=get_llm(),
            tools=[],  # 主 Agent 不持有业务工具
            system_prompt=system_prompt,
            middleware=[
                LabPhaseMiddleware(),
                LabGuardMiddleware(ctx, set(REQUIRED_PUBLIC_TOOLS)),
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
        raise AgentUnavailable("助手初始化失败") from exc
