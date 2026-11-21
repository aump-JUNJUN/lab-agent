"""Lab Agent MCP Server 入口：SSE，仅本机监听。"""

from __future__ import annotations

import logging

from fastmcp import FastMCP

from .server_config import MCP_HOST, MCP_PORT
from .tools.equipment_tools import register_equipment_tools
from .tools.kb_tools import register_kb_tools
from .tools.lab_query_tools import register_lab_query_tools
from .tools.lab_tools import register_lab_tools
from .tools.reservation_read_tools import register_reservation_read_tools
from .tools.reservation_write_tools import register_reservation_write_tools
from .tools.training_tools import register_training_tools

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

mcp = FastMCP(
    name="Lab-Agent-MCP",
    instructions=(
        "实验室预约系统的 MCP 网关，共 15 个工具：11 个只读 + 4 个写。"
        "所有工具使用调用方 Authorization 对应的当前登录用户身份；"
        "不接受 user_id / username / role 参数。"
        "写工具会立即写入，调用方必须先取得用户确认；"
        "确认、暂停与恢复由 Agent 的 HITL 负责，MCP 本身不做二次确认。"
        "个人培训、我的预约、爽约状态只返回当前登录用户记录。"
        "知识库工具只返回候选文档，不表示一定有答案。"
    ),
)

register_lab_tools(mcp)
register_training_tools(mcp)
register_lab_query_tools(mcp)
register_equipment_tools(mcp)
register_reservation_read_tools(mcp)
register_reservation_write_tools(mcp)
register_kb_tools(mcp)


if __name__ == "__main__":
    logging.getLogger("lab_agent.mcp").info(
        "starting MCP server on %s:%s", MCP_HOST, MCP_PORT
    )
    mcp.run(transport="sse", host=MCP_HOST, port=MCP_PORT) # 启动MCP Server，使用SSE协议，监听在MCP_HOST:MCP_PORT
