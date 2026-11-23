"""create_main_agent：主 Agent + lab-analyst / personal-analyst 装配。"""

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

from .config import (
    MAX_MODEL_CALLS,
    MAX_TOOL_CALLS,
    configure_deepagents,
    get_llm,
    get_rubric_llm,
)
from .rubric import (
    RUBRIC_MAX_ITERATIONS,
    load_readonly_rubric,
    record_rubric_evaluation,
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

# 公共/派生只读：L1.4 把知识库接进 lab-analyst，共 8 个。
# reservation_check_availability 会按当前 JWT 过滤培训/爽约状态，
# 但只返回实验室容量与可约原因，不返回他人记录。
PUBLIC_READ_TOOLS = frozenset(
    {
        "lab_list",
        "lab_get_today",
        "lab_get_detail",
        "lab_get_open_status",
        "lab_get_weekly_schedule",
        "equipment_list",
        "reservation_check_availability",
        "search_lab_docs",
    }
)
# 私有只读：只进 personal-analyst。身份由 JWT 透传，工具不接收 user_id。
PRIVATE_READ_TOOLS = frozenset(
    {
        "training_list_mine",
        "reservation_list_mine",
        "reservation_no_show_status",
    }
)
# 本层全部接线：11 个。LabGuardMiddleware 的审计名单也用这一组。
ALLOWED_READ_TOOLS = PUBLIC_READ_TOOLS | PRIVATE_READ_TOOLS
# L1.4 不再延后工具。留空集合，避免测试和导入对这个名字报错。
DEFERRED_READ_TOOLS = frozenset()
# L2.2 写工具已在 MCP 注册，但 L2.4 之前不挂到任何子 Agent。
WRITE_TOOLS = frozenset(
    {
        "reservation_create",
        "reservation_cancel",
        "reservation_check_in",
        "reservation_check_out",
    }
)
# MCP 已知全集：11 个只读 + 4 个写。这之外的名字一律 fail closed。
KNOWN_MCP_TOOLS = ALLOWED_READ_TOOLS | DEFERRED_READ_TOOLS | WRITE_TOOLS

# 子 Agent 必须精确持有的工具集。旧的 training-analyst 若还在，会算未授权子 Agent。
_EXPECTED_SUBAGENT_TOOLS = {
    "lab-analyst": PUBLIC_READ_TOOLS,
    "personal-analyst": PRIVATE_READ_TOOLS,
}


def _validate_subagent_tool_sets(subagents: list[dict]) -> None:
    """装配后核对每个子 Agent 的工具集合，防止 YAML 漏写或把私有工具塞进公共子 Agent。"""
    actual = {
        sub["name"]: {tool.name for tool in sub["tools"]}
        for sub in subagents
    }
    for name, expected in _EXPECTED_SUBAGENT_TOOLS.items():
        got = actual.get(name)
        if got is None:
            raise AgentUnavailable("AGENT_NOT_READY", f"缺少子 Agent：{name}")
        if got != expected:
            raise AgentUnavailable(
                "AGENT_NOT_READY",
                f"{name} 工具集不一致：多={sorted(got - expected)} "
                f"缺={sorted(expected - got)}",
            )
    extra_agents = set(actual) - set(_EXPECTED_SUBAGENT_TOOLS)
    if extra_agents:
        raise AgentUnavailable(
            "AGENT_NOT_READY",
            f"出现未授权子 Agent：{sorted(extra_agents)}",
        )


async def create_main_agent(ctx: LabContext, user_token: str, checkpointer=None):

    if ctx.role != "student":
        raise AgentUnavailable("AGENT_NOT_READY", "当前角色暂不支持智能助手")
    if not user_token.strip():
        raise AgentUnavailable("AUTH_REQUIRED", "缺少登录凭证")

    mcp_tools = await load_mcp_tools(user_token)
    if not mcp_tools:
        raise AgentUnavailable("AGENT_TOOLS_UNAVAILABLE", "业务工具暂不可用，请稍后重试")

    names = {tool.name for tool in mcp_tools}

    # 已接线的 11 个只读必须齐。已知集合之外的工具不能进模型视野。写工具在已知集合里，但不挂载。
    missing = ALLOWED_READ_TOOLS - names
    extra = names - KNOWN_MCP_TOOLS
    if missing:
        raise AgentUnavailable(
            "AGENT_NOT_READY",
            f"缺少必要工具：{sorted(missing)}",
        )
    if extra:
        raise AgentUnavailable(
            "AGENT_NOT_READY",
            f"出现未授权工具：{sorted(extra)}",
        )

    configs = load_subagent_configs()
    if not configs:
        raise AgentUnavailable("AGENT_NOT_READY", "子 Agent 配置不可用")

    # YAML 精确匹配工具名；随后再核对「挂上的集合」是否正好是本层接线。
    subagents = resolve_subagents(configs, mcp_tools)
    _validate_subagent_tool_sets(subagents)

    # 日期用这一轮 ctx.today，不再在这里取系统时间，避免和缓存 key 跨午夜对不上。
    system_prompt = MAIN_SYSTEM_PROMPT.format(
        display_name=ctx.name or ctx.username,
        role=ctx.role,
        today=ctx.today,
        weekday_text=ctx.weekday_text,
    ) + get_delegation_context_prompt(configs)

    configure_deepagents()

    # rubric 只在配置启用且依赖可用时挂上。grader 不拿工具，最多评一次。
    rubric = load_readonly_rubric()
    middleware = [
        LabPhaseMiddleware(),
        LabGuardMiddleware(ctx, set(ALLOWED_READ_TOOLS)),  # 当前白名单工具，打进审计日志中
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

    try:
        return create_deep_agent(
            model=get_llm(),
            tools=[],  # 主 Agent 不持有业务工具，只委派
            system_prompt=system_prompt,
            middleware=middleware,
            subagents=subagents,
            backend=StateBackend(),
            interrupt_on={},  # L2.4 才给写工具配暂停
            checkpointer=checkpointer,
            name="lab-main-agent",
        )
    except AgentUnavailable:
        raise
    except Exception as exc:
        logger.exception("create_main_agent failed")
        raise AgentUnavailable("AGENT_NOT_READY", "助手初始化失败") from exc


