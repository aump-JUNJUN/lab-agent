"""MCP Server 配置：只读环境变量，不加载 app.config.Settings。"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# backend/harness_engineering/mcp_server/server_config.py → parents[2] = backend
BASE_DIR = Path(__file__).resolve().parents[2]
load_dotenv(BASE_DIR / ".env", override=False)

# 业务FastAPI的URL地址 其中：8000 = 业务后端，9100 = MCP 网关，都在本机。
LAB_API_BASE_URL = os.getenv("LAB_API_BASE_URL", "http://127.0.0.1:8000").rstrip("/")

# MCP Server的地址和端口
MCP_HOST = os.getenv("LAB_MCP_HOST", "127.0.0.1")
MCP_PORT = int(os.getenv("LAB_MCP_PORT", "9100"))

HTTP_TIMEOUT = float(os.getenv("LAB_MCP_HTTP_TIMEOUT", "5"))
HTTP_MAX_CONNECTIONS = int(os.getenv("LAB_MCP_HTTP_MAX_CONNECTIONS", "20"))

if MCP_HOST not in {"127.0.0.1", "localhost"}:
    raise RuntimeError("L0 MCP Server 只允许绑定 127.0.0.1")

