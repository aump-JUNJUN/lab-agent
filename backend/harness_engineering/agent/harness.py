"""L0.3 最小中间件：phase 状态 + 角色守卫。

挂在 create_deep_agent(..., middleware=[...]) 上，在 Agent 跑的前后钩子里做事。
L0.3 不接 rubric / HITL；SSE 读 phase 是 L0.4 的事。
"""

from __future__ import annotations

import logging
from typing import NotRequired

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import AgentState

from .schema import AgentUnavailable, LabContext, Phase

logger = logging.getLogger("lab_agent.agent.harness")


class LabPhaseState(AgentState):
    """在默认 AgentState 上扩展 phase 字段，供流式层读取。"""

    phase: NotRequired[str]


class LabPhaseMiddleware(AgentMiddleware):

    """给运行状态打阶段标签，方便后续 SSE 展示「规划中 / 执行中 / 出结果」。

    - before_agent → planning
    - after_model 且模型要调工具 → executing
    - after_agent → result

    「用了 LangChain 中间件」≠「return 给大模型」。
    ==「在固定时机跑你的函数，return 的 dict 默认 merge 进 state」。
    """

    state_schema = LabPhaseState

    @property
    def name(self) -> str:
        return "LabPhaseMiddleware"

    def before_agent(self, state, runtime):
        return {"phase": Phase.planning.value}

    def after_model(self, state, runtime):
        messages = state.get("messages", [])
        if messages and getattr(messages[-1], "tool_calls", None):
            return {"phase": Phase.executing.value}
        return None

    def after_agent(self, state, runtime):
        return {"phase": Phase.result.value}


class LabGuardMiddleware(AgentMiddleware):
    """防御性角色检查：非 student 直接 AgentUnavailable。

    真正权限仍靠 FastAPI 鉴权 + MCP JWT 透传 + 业务 service；
    这里是装配入口之外的第二道闸。allowed_tools 目前只用于审计日志。
    """

    def __init__(self, ctx: LabContext, allowed_tools: set[str]):
        self._ctx = ctx
        self._allowed_tools = allowed_tools

    @property
    def name(self) -> str:
        return "LabGuardMiddleware"

    def before_agent(self, state, runtime):
        if self._ctx.role != "student":
            raise AgentUnavailable("AGENT_NOT_READY", "当前角色暂不支持智能助手")
        logger.info(
            "guard ok user_id=%s role=%s allowed_tools=%s",
            self._ctx.user_id,
            self._ctx.role,
            sorted(self._allowed_tools),
        )
        return None
