# L0.1 Spike Results

日期：2026-11-16  
环境：Windows 10 / conda env `lab-agent` / Python 3.12.16  
分支：`feat/l0-harness`

## 1. 环境

| 项 | 值 |
|---|---|
| Python | 3.12.16 |
| executable | `E:\Anaconda3\envs\lab-agent\python.exe` |
| 安装前快照 | `pip-freeze-before.txt` |
| 安装后快照 | `pip-freeze-after.txt` |

### 安装后关键版本

| 包 | 版本 |
|---|---|
| deepagents | 0.6.12 |
| langchain | 1.5.0 |
| langchain-core | 1.8.1（由 1.6.3 升级） |
| langgraph | 1.2.22（由 1.2.11 升级） |
| langchain-openai | 1.6.2 |
| langchain-mcp-adapters | 0.3.2 |
| fastmcp | 2.14.7 |
| fastapi | 0.115.13 |
| starlette | 0.46.2（为兼容 fastapi 从 1.10.0 降回） |

说明：首次 `pip install` 时阿里云 HTTP 镜像需加 `--trusted-host`；`fastmcp` 会拉高 `starlette`，与现有 `fastapi 0.115.13` 冲突，已固定回 `starlette<0.47`。

## 2. 四个 Spike

命令：

```bash
cd backend/scripts/spikes
python run_all.py
```

| Spike | 结果 | 要点 |
|---|---|---|
| 1 deepagents 建图+流式 | **PASS** | 能 `create_deep_agent`，看到 `echo` tool call 与流式文本 |
| 2 FastMCP 读 Authorization | **PASS** | `RESULT` 含 `Bearer spike-token-123` |
| 3 JWT 透传到业务 API | **PASS** | 带 header → 假 `/whoami` 收到同一 token；不带 → `NO_AUTH` |
| 4 默认 backend | **PASS** | 无 Docker 可建图；源码默认 `StateBackend()`，不是 `LocalShellBackend` |

### Spike 3 补充

`ToolError` 应从 `fastmcp.exceptions` 导入，不能从 `fastmcp` 顶层导入（2.14.7）。

### Spike 4 结论 / 最终后端选择

- **默认 backend：`StateBackend`**（`deepagents.graph`：`backend if backend is not None else StateBackend()`）
- 不依赖 Docker
- `execute`/shell 仅在使用实现了 `SandboxBackendProtocol` 的 backend 时可用
- **L0 选择：不传 `backend`，或显式传 `StateBackend()`；不上 Docker / LocalShell**

## 3. 现有测试

```bash
cd backend
python -c "import app.main"
python -m pytest -m "not integration" -q
```

| 检查 | 结果 |
|---|---|
| `import app.main` | OK |
| `pytest -m "not integration"` | **175 passed**, 13 deselected |

附带小修：`app/database.py` 对非 SQLite 才传 `pool_size` / `max_overflow`，否则单测内存 SQLite 在 import 时直接炸掉。

## 4. 版本锁定文件

已写入：`backend/requirements-harness.txt`

## 5. Go / No-Go

| 条件 | 状态 |
|---|---|
| deepagents 能建图、绑工具、流式 | ✅ |
| FastMCP 能读 Authorization | ✅ |
| header 能到 MCP 并传到业务 API | ✅ |
| 默认 backend 不依赖 Docker、不暴露 shell | ✅（StateBackend） |
| `pytest -m "not integration"` 通过 | ✅ |
| 版本已记录并锁定 | ✅ |

**结论：GO —— 可以进入 L0.2。**

## 6. 失败项与备选（已处理）

1. pip 镜像 untrusted → 加 `--trusted-host`
2. starlette 与 fastapi 冲突 → 固定 `starlette<0.47`
3. `run_all` 子进程 GBK 解码卡死 MCP 日志 → 日志改写文件 + UTF-8
4. `ToolError` 导入路径 → `fastmcp.exceptions.ToolError`
5. 单测 SQLite + max_overflow → `database.py` 条件化连接池参数
