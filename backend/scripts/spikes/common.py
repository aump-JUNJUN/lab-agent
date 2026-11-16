"""L0.1 spike 公共工具：版本打印、settings 加载、端口等待。

各个 spike_*.py / run_all.py 都会用到这里，避免重复写路径和探测逻辑。
"""

from __future__ import annotations

import socket
import sys
import time
from pathlib import Path

# ---------------------------------------------------------------------------
# 路径常量
# ---------------------------------------------------------------------------
# __file__ = .../backend/scripts/spikes/common.py
# parents[0] = spikes, parents[1] = scripts, parents[2] = backend
BACKEND_ROOT = Path(__file__).resolve().parents[2]
SPIKES_DIR = Path(__file__).resolve().parent

# 模块被 import 时就尽量把 backend 放进 sys.path，
# 这样后面 `from app.config import settings` 才能找到包。
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def ensure_backend_path() -> Path:
    """保证可以从任意工作目录 `import app...`。

    直接用 python spike_xx.py 跑脚本时，默认 sys.path 不一定含 backend，
    所以这里再检查一次并插入。
    """
    if str(BACKEND_ROOT) not in sys.path:
        sys.path.insert(0, str(BACKEND_ROOT))
    return BACKEND_ROOT


def print_versions() -> dict[str, str]:
    """打印并返回本机 Python / 关键依赖版本，方便写进 SPIKE_RESULTS。"""
    ensure_backend_path()

    # 先记解释器信息
    versions: dict[str, str] = {
        "python": sys.version.split()[0],
        "executable": sys.executable,
    }

    # 再逐个探测 harness 相关包；缺包时记 MISSING，不直接抛错
    for name in (
        "deepagents",
        "langchain",
        "langchain_core",
        "langgraph",
        "langchain_openai",
        "langchain_mcp_adapters",
        "fastmcp",
        "httpx",
        "fastapi",
        "yaml",
    ):
        try:
            # PyYAML 的 import 名是 yaml，其它包名与模块名一致
            mod = __import__(name if name != "yaml" else "yaml")
            versions[name] = getattr(mod, "__version__", "unknown")
        except Exception as exc:  # noqa: BLE001
            versions[name] = f"MISSING ({exc.__class__.__name__})"

    for key, value in versions.items():
        print(f"{key}: {value}")
    return versions


def load_settings():
    """加载 backend 的 pydantic settings（含 .env 里的 LLM 等配置）。"""
    ensure_backend_path()
    from app.config import settings

    return settings


def wait_port(host: str, port: int, timeout: float = 20.0) -> None:
    """阻塞等待某个 TCP 端口可连接，超时则抛 TimeoutError。

    run_all 起 MCP / 假业务 API 子进程后，要用这个确认服务真的 listen 了，
    再去跑对应的 client，避免「连得太早」。
    """
    deadline = time.time() + timeout
    last_err: Exception | None = None
    while time.time() < deadline:
        try:
            # 能建连就说明端口已经在听
            with socket.create_connection((host, port), timeout=1.0):
                return
        except OSError as exc:
            last_err = exc
            time.sleep(0.2)
    raise TimeoutError(f"Port {host}:{port} not ready: {last_err}")


def port_open(host: str, port: int) -> bool:
    """非阻塞探测：端口当前是否已被占用 / 已在监听。

    用于 run_all 启动前告警「19100 已被占用」这类情况。
    """
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False
