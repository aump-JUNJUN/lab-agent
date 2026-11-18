"""Lab Agent MCP Server 入口：SSE，仅本机监听。"""

from __future__ import annotations

import logging

from fastmcp import FastMCP

from .server_config import MCP_HOST, MCP_PORT
from .tools.lab_tools import register_lab_tools
from .tools.training_tools import register_training_tools

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

mcp = FastMCP(
    name="Lab-Agent-MCP",
    instructions=(
        "实验室预约系统的只读 MCP 网关。"
        "所有查询使用调用方 Authorization 对应的当前登录用户身份；"
        "不提供写操作，不接受 user_id 参数。"
        "个人培训查询只返回调用方 Authorization 对应的当前登录用户记录；"
        "不接受 user_id 参数。"
    ),
)

register_lab_tools(mcp)
register_training_tools(mcp)


if __name__ == "__main__":
    logging.getLogger("lab_agent.mcp").info(
        "starting MCP server on %s:%s", MCP_HOST, MCP_PORT
    )
    mcp.run(transport="sse", host=MCP_HOST, port=MCP_PORT) # 启动MCP Server，使用SSE协议，监听在MCP_HOST:MCP_PORT
