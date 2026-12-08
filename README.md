# Lab Agent — 实验室预约与智能助手

**中文** | [English](./README.en.md)

<!-- CI 徽章：推送到 GitHub 后取消注释，把 OWNER/REPO 换成实际仓库
[![backend-tests](https://github.com/OWNER/REPO/actions/workflows/backend-tests.yml/badge.svg)](https://github.com/OWNER/REPO/actions/workflows/backend-tests.yml)
-->

面向高校 / 科研场景的**实验室预约管理系统**，并内置可开关的 **Agent 对话助手**：学生用自然语言查询规则与空档、发起预约相关操作；写操作在真正落库前需人工确认（HITL）。

本仓库是前后端一体的单体项目：业务 API 与 Agent 装配同进程，工具经本机 MCP 网关回调业务接口，会话存档使用 SQLite checkpointer。

---

## 界面速览

下面按「学生发起 → 人工确认 → 双方查看」的顺序走一遍。

**1. 对话预约**：学生用自然语言描述需求，助手整理成结构化预约并提交。

![AI 智能助手：对话预约](docs/images/lab-reservation.png)

**2. 写操作确认**：真正落库前图会暂停，前端展示确认卡；15 分钟内有效，处理前输入框保持锁定。

![写操作确认卡](docs/images/review-card.png)

**3. 我的预约**：提交后记录进入「待审核」，学生可在此查看状态或取消。

![我的预约记录](docs/images/my-reservations.png)

**4. 管理员审核**：管理员在审核页看到同一条申请（2026-12-15 14:00–15:00），可直接通过或拒绝。

![管理员：预约审核](docs/images/admin-review.png)

---

## 能做什么

**业务侧（传统 Web）**

- 用户注册登录（JWT）、角色区分（学生 / 管理员）
- 实验室、设备、作息与临时闭馆管理
- 预约创建 / 审核 / 签到签退、爽约与培训记录
- 本地知识库文档检索（预约规则、安全规范等）

**Agent 侧（学生入口：智能助手）**

- SSE 流式对话：阶段、工具调用、正文增量推送
- 主 Agent 委派子 Agent：实验室分析、个人预约分析；写通道打开后再挂预约办事员
- 写工具调用前中断：前端确认卡批准 / 拒绝后再继续图执行
- 按用户隔离的会话存档、同 thread 串行锁、中断过期与刷新后状态恢复
- 可选评分（rubric）与本地 JSONL trace，便于排查与评测

默认配置下 Agent **关闭**、写通道 **关闭**；打开后仍可按开关分步启用装配与 HTTP。

---

## 技术栈

| 层 | 选型 |
|----|------|
| 前端 | Vue 3、Vite、Vue Router、Element Plus |
| 业务后端 | FastAPI、SQLAlchemy、MySQL、Alembic、JWT |
| Agent | LangGraph / LangChain、deepagents、MCP（FastMCP） |
| 知识库 | Chroma + sentence-transformers |
| 会话存档 | LangGraph AsyncSqliteSaver（本机 SQLite） |

---

## 架构一览

```text
浏览器 (Vue)
  ├─ 业务页面 ──HTTP──► FastAPI /api/*  ──► MySQL
  └─ 智能助手 ──SSE──► /api/ai/chat/stream|resume|state
                          │
                          ▼
                   stream_adapter / interrupts / checkpointer
                          │
                          ▼
                   主 Agent（委派 task）
                          │
          ┌───────────────┼───────────────┐
          ▼               ▼               ▼
     lab-analyst   personal-analyst  reservation-clerk*
          │               │               │
          └───────────────┴───────────────┘
                          │
                          ▼
                   MCP Server (本机)
                          │
                          ▼
                   业务 HTTP API（带用户 JWT）

* reservation-clerk 仅在写开关打开时装配，写工具经 HITL 确认后执行
```

更细的启动顺序、迁移与排障见 [部署与运行手册](./部署与运行手册.md)。

---

## 快速开始

> 完整步骤（环境变量、空库建表、备份回滚、日志含义）以部署手册为准。下面是最短路径。

### 1. 准备环境

- Python 3.12（建议虚拟环境）
- MySQL（`utf8mb4`）
- Node.js `^22.18.0` 或 `>=24.12.0`

创建开发库：

```sql
CREATE DATABASE lab_agent CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
```

### 2. 后端

在 `backend/` 下复制 `.env.example` 为 `.env` 并填写（**不要提交真实密钥**）：

```text
DATABASE_URL=mysql+pymysql://root:<DB_PASSWORD>@127.0.0.1:3306/lab_agent?charset=utf8mb4
JWT_SECRET_KEY=<CHANGE_ME_LONG_RANDOM_STRING>
LLM_API_KEY=<YOUR_LLM_API_KEY>
LLM_MODEL=<YOUR_MODEL_NAME>
LLM_BASE_URL=<YOUR_LLM_BASE_URL>
```

```powershell
cd backend
pip install -r requirements.txt
pip install -r requirements-harness.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

空库请按手册 **4.2**（先启动一次 `create_all`，再 `alembic stamp head`）；已有库用 `alembic upgrade head`。

需要 Agent 对话时，在 `.env` 中按需打开，例如：

```text
LAB_AGENT_ENABLED=true
# 写工具装配 + HTTP 确认通道（均默认 false，按需开启）
# LAB_AGENT_WRITE_ENABLED=true
# LAB_AGENT_WRITE_HTTP_ENABLED=true
```

MCP 网关默认监听本机 `9100`，需在 `backend/` 下单独启动一个进程：

```powershell
python -m harness_engineering.mcp_server.server_main
```

### 3. 前端

回到仓库根目录：

```powershell
cd frontend
npm install
npm run dev
```

浏览器打开 `http://127.0.0.1:5173`。接口基址见 `frontend/.env.development`。

### 4. 首次使用

在页面注册的账号默认是 `student`。需要管理员权限时，注册后在数据库改角色，再重新登录：

```sql
UPDATE users SET role = 'admin' WHERE username = '<用户名>';
```

更多说明见 [部署与运行手册](./部署与运行手册.md#4-准备数据库)。

---

## 目录结构

```text
lab-agent/
├── README.md                 # 本文件
├── 部署与运行手册.md          # 本机部署、迁移、日志与排障
├── docs/images/              # README 截图
├── frontend/                 # Vue 前端
│   ├── src/views/            # 业务页 + AIChat
│   ├── src/composables/      # 聊天编排（发送 / 恢复 / 刷新补状态）
│   └── src/utils/            # SSE 解析、聊天状态机、会话缓存
└── backend/
    ├── app/                  # 业务 API、模型、服务、鉴权
    ├── alembic/              # 数据库迁移
    ├── harness_engineering/  # Agent 与接入层（与业务解耦的一包）
    │   ├── agent/            # 主 Agent、子 Agent YAML、工具契约、中间件
    │   ├── api_view/         # SSE 适配、中断、checkpointer、锁、trace
    │   └── mcp_server/       # MCP 工具网关（只读 + 写工具）
    ├── data/kb/              # 知识库原文（规则文档）
    ├── tests/                # 单元 / harness / API 测试
    └── scripts/              # smoke、契约检查、评测辅助
```

---

## Agent 接口摘要

| 方法 | 路径 | 作用 |
|------|------|------|
| `POST` | `/api/ai/chat/stream` | 普通聊天，SSE；body 不带 resume |
| `POST` | `/api/ai/chat/{thread_id}/resume` | 批准 / 拒绝待确认操作 |
| `GET` | `/api/ai/chat/{thread_id}/state` | 查询是否仍有待确认（刷新后补卡） |

仅学生角色可进入助手。写通道全开时，请求体须带 `client: "l3"`，否则返回 `CLIENT_UPGRADE_REQUIRED`。

流式事件由 `stream_adapter` 从图事件翻译而来（token、phase、tool、interrupt、done、error 等），业务错误以稳定的 `error_code` 呈现，避免把内部细节直接推到页面。

---

## 测试

```powershell
# 后端（默认跳过需 MySQL 的 integration）
cd backend
python -m pytest
```

```powershell
# 前端状态机 / SSE 解析等
cd frontend
npm test
```

集成测试需另设 `TEST_DATABASE_URL`，且库名必须为 `lab_agent_test`。覆盖说明见 `backend/tests/COVERAGE.md`。

---

## 文档与说明

| 文档 | 内容 |
|------|------|
| [部署与运行手册](./部署与运行手册.md) | 环境变量、建库迁移、启动停止、备份、日志、常见故障 |
| [README.en.md](./README.en.md) | English README（内容对等） |
| [frontend/README.md](./frontend/README.md) | 前端环境与常用命令 |

---

## 设计上的几点取舍

- **业务与 Agent 分层**：预约规则、幂等、权限仍在 FastAPI 服务里落地；Agent 只通过 MCP 调已有 API，不另开一套写库路径。
- **写操作默认关闭**：避免演示环境误写；打开写装配后仍需 HTTP 通道与前端确认卡，图能停、页面也能恢复。
- **会话按用户隔离**：公开 `thread_id` 给前端；内部 checkpoint key 带上 JWT 用户 id，避免串档。
- **失败可观测**：访问日志、慢请求、本地 trace；Agent 不可用时 fail-closed，不静默降级成「假成功」。

---

## 来源与致谢

本项目的原始底座来自「青戈」（[课程链接](https://ai.codenice.cn/free/ai-smart-lab-booking)），在此致谢。原始代码版权归原作者所有，使用范围以原项目约定为准；我们在该底座上对业务层做了整体重构，并新增了 Agent 对话链路（LangGraph 装配、MCP 工具网关、HITL 确认、会话存档与评测）。当前仓库中的业务规则、页面与 Agent 实现均在此基础上重新设计与实现。

---

## License

本项目采用 [MIT License](./LICENSE)。

Copyright (c) 2026 June
