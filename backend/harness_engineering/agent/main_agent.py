"""create_main_agent：装配主 Agent 与只读/写端子 Agent。

写开关打开时额外挂 reservation-clerk（HITL）；工具集与 interrupt_on 校验失败则 fail-closed。
"""

from __future__ import annotations

import logging

from deepagents import create_deep_agent

try:
    from deepagents import RubricMiddleware
except ImportError:  # pragma: no cover - 版本兜底
    RubricMiddleware = None  # type: ignore[misc, assignment]
from deepagents.backends import StateBackend
from langchain.agents.middleware import (
    ModelCallLimitMiddleware,
    ToolCallLimitMiddleware,
)

from app.config import settings

from .config import (
    MAX_MODEL_CALLS,
    MAX_TOOL_CALLS,
    configure_deepagents,
    get_llm,
    get_rubric_llm,
)
from .rubric import (
    RUBRIC_MAX_ITERATIONS,
    load_rubric,
    record_rubric_evaluation,
)
from .harness import LabGuardMiddleware, LabPhaseMiddleware
from .memory.prompts import build_main_system_prompt
from .schema import AgentUnavailable, LabContext
from .tool_contract import (
    ALLOWED_READ_TOOLS,
    ALLOWED_WRITE_TOOLS,
    CLERK_TOOLS,
    DEFERRED_READ_TOOLS,
    HITL_TOOLS,
    KNOWN_MCP_TOOLS,
    PRIVATE_READ_TOOLS,
    PUBLIC_READ_TOOLS,
    READONLY_SUBAGENT_TOOLS,
    WRITE_SUBAGENT_TOOLS,
    WRITE_TOOLS,
)
from .subagents.loader import (
    get_delegation_context_prompt,
    load_subagent_configs,
    resolve_subagents,
)
from .tools.mcp_client import load_mcp_tools

logger = logging.getLogger("lab_agent.agent")

# 兼容旧测试：from harness_engineering.agent.main_agent import ALLOWED_READ_TOOLS
__all__ = [
    "ALLOWED_READ_TOOLS",
    "ALLOWED_WRITE_TOOLS",
    "CLERK_TOOLS",
    "DEFERRED_READ_TOOLS",
    "HITL_TOOLS",
    "KNOWN_MCP_TOOLS",
    "PRIVATE_READ_TOOLS",
    "PUBLIC_READ_TOOLS",
    "WRITE_TOOLS",
    "create_main_agent",
]


def _validate_subagent_tool_sets(
    subagents: list[dict],
    expected: dict[str, frozenset[str]],
    *,
    write_enabled: bool,
) -> None:
    """装配后核对每个子 Agent 的工具集合。写工具只能出现在 clerk 上。"""
    actual = {
        sub["name"]: {tool.name for tool in sub["tools"]}
        for sub in subagents
    }
    for name, want in expected.items():
        got = actual.get(name)
        if got is None:
            raise AgentUnavailable("AGENT_NOT_READY", f"缺少子 Agent：{name}")
        if got != set(want):
            raise AgentUnavailable(
                "AGENT_NOT_READY",
                f"{name} 工具集不一致：多={sorted(got - set(want))} "
                f"缺={sorted(set(want) - got)}",
            )
    extra_agents = set(actual) - set(expected)
    if extra_agents:
        raise AgentUnavailable(
            "AGENT_NOT_READY",
            f"出现未授权子 Agent：{sorted(extra_agents)}",
        )
    for name, tools in actual.items():
        if name != "reservation-clerk" and tools & WRITE_TOOLS:
            raise AgentUnavailable(
                "AGENT_NOT_READY",
                f"只读子 Agent {name} 出现写工具：{sorted(tools & WRITE_TOOLS)}",
            )
    if not write_enabled and "reservation-clerk" in actual:
        raise AgentUnavailable("AGENT_NOT_READY", "写开关关闭时不应加载 clerk")


async def create_main_agent(ctx: LabContext, user_token: str, checkpointer=None):

    if ctx.role != "student":
        raise AgentUnavailable("AGENT_NOT_READY", "当前角色暂不支持智能助手")
    if not user_token.strip():
        raise AgentUnavailable("AUTH_REQUIRED", "缺少登录凭证")

    write_enabled = settings.LAB_AGENT_WRITE_ENABLED
    # 写开却没有 saver：能暂停但恢复不了，直接失败，不降级成只读。
    if write_enabled and checkpointer is None:
        from harness_engineering.api_view.checkpointer import CheckpointUnavailable

        raise CheckpointUnavailable("写开关已打开，但 checkpointer 未就绪")

    mcp_tools = await load_mcp_tools(user_token)
    if not mcp_tools:
        raise AgentUnavailable("AGENT_TOOLS_UNAVAILABLE", "业务工具暂不可用，请稍后重试")

    names = {tool.name for tool in mcp_tools}

    # 11 个只读必须齐。写开关打开时 4 个写工具也必须齐。已知集合之外 fail closed。
    missing = ALLOWED_READ_TOOLS - names
    extra = names - KNOWN_MCP_TOOLS
    if missing:
        raise AgentUnavailable(
            "AGENT_NOT_READY",
            f"缺少必要工具：{sorted(missing)}",
        )
    if write_enabled:
        missing_write = WRITE_TOOLS - names
        if missing_write:
            raise AgentUnavailable(
                "AGENT_NOT_READY",
                f"缺少写工具：{sorted(missing_write)}",
            )
    if extra:
        raise AgentUnavailable(
            "AGENT_NOT_READY",
            f"出现未授权工具：{sorted(extra)}",
        )

    configs = load_subagent_configs(write_enabled=write_enabled)
    if not configs:
        raise AgentUnavailable("AGENT_NOT_READY", "子 Agent 配置不可用")

    # YAML 精确匹配工具名；随后再核对「挂上的集合」是否正好是本层接线。
    subagents = resolve_subagents(configs, mcp_tools, write_enabled=write_enabled)
    expected = WRITE_SUBAGENT_TOOLS if write_enabled else READONLY_SUBAGENT_TOOLS
    _validate_subagent_tool_sets(subagents, expected, write_enabled=write_enabled)

    # 日期用这一轮 ctx.today，不再在这里取系统时间，避免和缓存 key 跨午夜对不上。
    system_prompt = build_main_system_prompt(
        ctx, write_enabled=write_enabled
    ) + get_delegation_context_prompt(configs)

    configure_deepagents()

    # rubric 只在配置启用且依赖可用时挂上。grader 不拿工具，最多评一次。
    # 只作为「是否挂 RubricMiddleware」的开关；真正文本由 ai.py 每请求注入。
    rubric = load_rubric(write_enabled=write_enabled)
    middleware = [
        LabPhaseMiddleware(),
        LabGuardMiddleware(
            ctx,
            set(ALLOWED_READ_TOOLS | (WRITE_TOOLS if write_enabled else frozenset())),
        ),
        ModelCallLimitMiddleware(
            run_limit=MAX_MODEL_CALLS,
            exit_behavior="error",
        ),
        ToolCallLimitMiddleware(
            run_limit=MAX_TOOL_CALLS,
            exit_behavior="error",
        ),
    ]
    
    if rubric and RubricMiddleware is not None:
        middleware.append(
            RubricMiddleware(
                model=get_rubric_llm(),
                max_iterations=RUBRIC_MAX_ITERATIONS,
                tools=[],
                on_evaluation=record_rubric_evaluation,
            )
        )

    if write_enabled:
        clerk = next(s for s in subagents if s["name"] == "reservation-clerk")
        logger.info(
            "write_enabled=true checkpointer=%s clerk_tools=%s interrupt_on=%s",
            "set" if checkpointer is not None else "none",
            len(clerk["tools"]),
            sorted(clerk.get("interrupt_on") or {}),
        )
    else:
        logger.info(
            "write_enabled=false subagents=%s",
            [s["name"] for s in subagents],
        )

    try:
        return create_deep_agent(
            model=get_llm(),
            tools=[],  # 主 Agent 不持有业务工具，只委派
            system_prompt=system_prompt,
            middleware=middleware,
            subagents=subagents,
            backend=StateBackend(),
            interrupt_on={},  # HITL 只配在 clerk 子 Agent 上
            checkpointer=checkpointer,
            name="lab-main-agent",
        )
    except AgentUnavailable:
        raise
    except Exception as exc:
        logger.exception("create_main_agent failed")
        raise AgentUnavailable("AGENT_NOT_READY", "助手初始化失败") from exc


