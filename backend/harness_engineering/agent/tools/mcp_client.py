"""按用户 token 加载 MCP 工具（每次新建 client，不缓存）。

这是 Agent 侧加载器，不是 MCP 工具本身：连 :9100 SSE，把远端工具拉成
LangChain BaseTool 列表，再交给 create_main_agent / lab-analyst 使用。
"""

from __future__ import annotations

import asyncio
import logging

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient

from ..config import MCP_CONNECT_RETRIES, MCP_SSE_URL

logger = logging.getLogger("lab_agent.agent.mcp")


def _auth_header(token: str) -> str:
    """规范化 Authorization：空串返回空；缺 Bearer 前缀则补上。"""
    token = token.strip()
    if not token:
        return ""
    if token.lower().startswith("bearer "):
        return token
    return f"Bearer {token}"


async def load_mcp_tools(user_token: str) -> list[BaseTool]:
    """用当前学生 token 拉取 MCP 工具列表。

    - 每次调用新建 MultiServerMCPClient，不复用全局缓存（避免串 token）；
    - Authorization 只放在本次 client 配置的 headers 里；
    - get_tools() 只列工具，真正鉴权发生在后续工具调用打业务 API 时；
    - 连接失败按 MCP_CONNECT_RETRIES 指数退避重试，全部失败返回 []（由装配层 fail closed）；
    - 日志只记工具名/次数，不打印 token。
    """
    auth = _auth_header(user_token)
    if not auth:
        logger.warning("load_mcp_tools: empty user token")
        return []

    for attempt in range(1, MCP_CONNECT_RETRIES + 1):
        try:
            # 按用户建 client：SSE URL + 本次请求的 Authorization
            client = MultiServerMCPClient(
                {
                    "lab": {
                        "url": MCP_SSE_URL,
                        "transport": "sse",
                        "headers": {"Authorization": auth},
                    }
                }
            )
            tools = await client.get_tools()
            logger.info(
                "MCP tools loaded count=%s names=%s",
                len(tools),
                [tool.name for tool in tools],
            )
            return tools
        except Exception as exc:
            logger.warning(
                "MCP connect attempt %s/%s failed: %s",
                attempt,
                MCP_CONNECT_RETRIES,
                exc.__class__.__name__,
            )
            if attempt < MCP_CONNECT_RETRIES:
                # 0.5s, 1s, 2s ...
                await asyncio.sleep(0.5 * (2 ** (attempt - 1)))

    logger.error(
        "MCP unavailable after %s attempts url=%s",
        MCP_CONNECT_RETRIES,
        MCP_SSE_URL,
    )
    return []
