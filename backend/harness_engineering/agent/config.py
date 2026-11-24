"""LLM / MCP / 限流 / deepagents HarnessProfile。"""

from __future__ import annotations

import os

from deepagents import (
    GeneralPurposeSubagentProfile,
    HarnessProfile,
    register_harness_profile,
)
from langchain_openai import ChatOpenAI

from app.config import settings

from .schema import AgentUnavailable

# MCP SSE 地址；Agent 侧 MultiServerMCPClient 连这里拉工具
MCP_SSE_URL = os.getenv("LAB_MCP_SSE_URL", "http://127.0.0.1:9100/sse")
# 连不上 MCP 时的重试次数（指数退避在 mcp_client 里）
MCP_CONNECT_RETRIES = int(os.getenv("LAB_MCP_CONNECT_RETRIES", "3"))

# 主 Agent 单轮调用上限，防止死循环刷模型/工具
MAX_MODEL_CALLS = int(os.getenv("LAB_AGENT_MAX_MODEL_CALLS", "20"))
MAX_TOOL_CALLS = int(os.getenv("LAB_AGENT_MAX_TOOL_CALLS", "12"))

# 子 Agent（lab-analyst）更紧的上限：工具失败时别反复重试
SUBAGENT_MAX_MODEL_CALLS = int(os.getenv("LAB_AGENT_SUBAGENT_MAX_MODEL_CALLS", "8"))
SUBAGENT_MAX_TOOL_CALLS = int(os.getenv("LAB_AGENT_SUBAGENT_MAX_TOOL_CALLS", "6"))
# clerk 要先查再写，再加改参重查，沿用 8/6 容易在确认前就被掐断。
CLERK_MAX_MODEL_CALLS = int(os.getenv("LAB_AGENT_CLERK_MAX_MODEL_CALLS", "12"))
CLERK_MAX_TOOL_CALLS = int(os.getenv("LAB_AGENT_CLERK_MAX_TOOL_CALLS", "10"))

# 从模型可见工具里拿掉文件/shell。
# task / write_todos 必须留着：委派靠 task，L0.8 待办面板靠 write_todos。
L0_EXCLUDED_TOOLS = frozenset(
    {
        "ls",
        "read_file",
        "write_file",
        "edit_file",
        "glob",
        "grep",
        "execute",
    }
)

# 进程内只注册一次 HarnessProfile，避免重复 merge
_profile_registered = False


def configure_deepagents() -> None:
    """注册 L0 用的 deepagents HarnessProfile（幂等）。

    - 关闭默认 general-purpose 子 Agent，避免实验室问题被委派到无业务工具的通用子 Agent；
    - excluded_tools 隐藏文件与 shell 工具；
    - key 用 "openai"：当前 ChatOpenAI（含 DeepSeek）解析到的是 openai provider。
    """
    global _profile_registered
    if _profile_registered:
        return
    register_harness_profile(  # 给openai模型注册一个专用的配置，key : value
        "openai",
        HarnessProfile(
            general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False),  #关闭通用的子agent
            excluded_tools=L0_EXCLUDED_TOOLS, # 拿掉文件/shell工具
        ),
    )
    _profile_registered = True


def get_rubric_llm() -> ChatOpenAI:
    """评分模型：同一供应商，temperature=0、非流式。不影响主 Agent。"""
    if not settings.LLM_API_KEY:
        raise AgentUnavailable("LLM_UNCONFIGURED", "LLM 未配置，助手暂不可用")
    # 优先用 LAB_RUBRIC_MODEL；没配时退回主对话模型，避免缺配置直接挂掉。
    return ChatOpenAI(
        model=settings.LAB_RUBRIC_MODEL or settings.LLM_MODEL,
        base_url=settings.LLM_BASE_URL,
        api_key=settings.LLM_API_KEY,
        temperature=0,
        max_tokens=512,
        timeout=30,
        max_retries=1,
        streaming=False,
    )


def get_llm() -> ChatOpenAI:
    """从 app.settings 构造 ChatOpenAI；缺 key 则 AgentUnavailable。"""
    if not settings.LLM_API_KEY:
        raise AgentUnavailable("LLM_UNCONFIGURED", "LLM 未配置，助手暂不可用")
    return ChatOpenAI(
        model=settings.LLM_MODEL,
        base_url=settings.LLM_BASE_URL,
        api_key=settings.LLM_API_KEY,
        temperature=0.2,
        max_tokens=2048,
        timeout=60,
        max_retries=2,
        streaming=True,
    )
