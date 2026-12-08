# Lab Agent — Lab Reservation & Intelligent Assistant

[中文](./README.md) | **English**

<!-- CI badge: after pushing to GitHub, uncomment and replace OWNER/REPO
[![backend-tests](https://github.com/OWNER/REPO/actions/workflows/backend-tests.yml/badge.svg)](https://github.com/OWNER/REPO/actions/workflows/backend-tests.yml)
-->

A **lab reservation management system** for universities and research teams, with an optional **Agent chat assistant**: students query rules and availability in natural language and initiate reservation-related actions; write operations require human confirmation (HITL) before they hit the database.

This repo is a full-stack monorepo: the business API and Agent run in one process. Tools call back into the business APIs through a local MCP gateway. Conversation state is stored with a SQLite checkpointer.

---

## UI Preview

The screenshots follow one flow: student request → human confirmation → both sides see the result.

**1. Book in chat**: the student describes the reservation in natural language; the assistant structures it and submits.

![AI assistant: booking in chat](docs/images/lab-reservation.png)

**2. Confirm before write**: the graph pauses before the write, and the UI shows a confirm card. It is valid for 15 minutes, and the composer stays locked until it is handled.

![Write confirmation card](docs/images/review-card.png)

**3. My reservations**: the submitted record shows as Pending review; the student can check its status or cancel.

![My reservations](docs/images/my-reservations.png)

**4. Admin review**: the admin sees the same request (2026-12-15, 14:00–15:00) in the review queue and can approve or reject it.

![Admin: reservation review](docs/images/admin-review.png)

---

## Features

**Business (classic Web)**

- Sign-up / login (JWT), roles (student / admin)
- Labs, equipment, schedules, and temporary closures
- Create / approve reservations, check-in / check-out, no-shows, training records
- Local knowledge-base search (booking rules, safety policies, etc.)

**Agent (student entry: intelligent assistant)**

- SSE streaming: phases, tool calls, incremental answer text
- Main agent delegates to sub-agents: lab analysis, personal reservations; reservation clerk is attached only when the write channel is on
- Interrupt before write tools: frontend confirm card → approve / reject → resume the graph
- Per-user conversation checkpoints, per-thread serial locks, interrupt TTL, and state restore after refresh
- Optional rubric scoring and local JSONL traces for debugging / eval

By default the Agent is **off** and the write channel is **off**. You can enable assembly and HTTP step by step via flags.

---

## Tech Stack

| Layer | Choice |
|-------|--------|
| Frontend | Vue 3, Vite, Vue Router, Element Plus |
| Business backend | FastAPI, SQLAlchemy, MySQL, Alembic, JWT |
| Agent | LangGraph / LangChain, deepagents, MCP (FastMCP) |
| Knowledge base | Chroma + sentence-transformers |
| Checkpoints | LangGraph AsyncSqliteSaver (local SQLite) |

---

## Architecture

```text
Browser (Vue)
  ├─ Business pages ──HTTP──► FastAPI /api/*  ──► MySQL
  └─ Assistant     ──SSE──► /api/ai/chat/stream|resume|state
                          │
                          ▼
                   stream_adapter / interrupts / checkpointer
                          │
                          ▼
                   Main agent (delegates via task)
                          │
          ┌───────────────┼───────────────┐
          ▼               ▼               ▼
     lab-analyst   personal-analyst  reservation-clerk*
          │               │               │
          └───────────────┴───────────────┘
                          │
                          ▼
                   MCP Server (localhost)
                          │
                          ▼
                   Business HTTP APIs (with user JWT)

* reservation-clerk is assembled only when writes are enabled;
  write tools run after HITL confirmation
```

For startup order, migrations, and troubleshooting, see the [Deployment & Operations Guide](./部署与运行手册.md) (Chinese).

---

## Quick Start

> Full steps (env vars, empty DB bootstrap, backup/rollback, log meanings) are in the deployment guide. Below is the shortest path.

### 1. Prerequisites

- Python 3.12 (virtualenv recommended)
- MySQL (`utf8mb4`)
- Node.js `^22.18.0` or `>=24.12.0`

Create the development database:

```sql
CREATE DATABASE lab_agent CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
```

### 2. Backend

Copy `backend/.env.example` to `backend/.env` and fill it in (**never commit real secrets**):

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

For an empty database, follow guide **§4.2** (start once so `create_all` runs, then `alembic stamp head`). For an existing DB, run `alembic upgrade head`.

To enable Agent chat, set flags in `.env` as needed:

```text
LAB_AGENT_ENABLED=true
# Write-tool assembly + HTTP confirm channel (both default false)
# LAB_AGENT_WRITE_ENABLED=true
# LAB_AGENT_WRITE_HTTP_ENABLED=true
```

The MCP gateway listens on localhost `9100` by default. Start it as a separate process under `backend/`:

```powershell
python -m harness_engineering.mcp_server.server_main
```

### 3. Frontend

From the repo root:

```powershell
cd frontend
npm install
npm run dev
```

Open `http://127.0.0.1:5173`. API base URL is in `frontend/.env.development`.

### 4. First login

Accounts registered in the UI default to `student`. For admin access, change the role in the database and log in again:

```sql
UPDATE users SET role = 'admin' WHERE username = '<username>';
```

More detail: [Deployment & Operations Guide — §4](./部署与运行手册.md#4-准备数据库).

---

## Repository Layout

```text
lab-agent/
├── README.md                 # Chinese README
├── README.en.md              # This file
├── 部署与运行手册.md          # Local deploy, migrations, logs, troubleshooting
├── docs/images/              # README screenshots
├── frontend/                 # Vue frontend
│   ├── src/views/            # Business pages + AIChat
│   ├── src/composables/      # Chat orchestration (send / resume / refresh state)
│   └── src/utils/            # SSE parser, chat state machine, session cache
└── backend/
    ├── app/                  # Business APIs, models, services, auth
    ├── alembic/              # DB migrations
    ├── harness_engineering/  # Agent + HTTP adaptation (separate from business app)
    │   ├── agent/            # Main agent, sub-agent YAML, tool contracts, middleware
    │   ├── api_view/         # SSE adapter, interrupts, checkpointer, locks, trace
    │   └── mcp_server/       # MCP tool gateway (read + write tools)
    ├── data/kb/              # Knowledge-base source docs
    ├── tests/                # Unit / harness / API tests
    └── scripts/              # Smoke checks, contract checks, eval helpers
```

---

## Agent API Summary

| Method | Path | Purpose |
|--------|------|---------|
| `POST` | `/api/ai/chat/stream` | Normal chat over SSE; body must not include resume |
| `POST` | `/api/ai/chat/{thread_id}/resume` | Approve / reject a pending confirmation |
| `GET` | `/api/ai/chat/{thread_id}/state` | Whether a confirmation is still pending (restore card after refresh) |

Only the student role can use the assistant. When the write channel is fully on, the request body must include `client: "l3"`; otherwise the server returns `CLIENT_UPGRADE_REQUIRED`.

Streaming events are translated from graph events by `stream_adapter` (token, phase, tool, interrupt, done, error, …). Business failures use stable `error_code` values so internal details are not pushed to the UI.

---

## Tests

```powershell
# Backend (integration tests that need MySQL are skipped by default)
cd backend
python -m pytest
```

```powershell
# Frontend state machine / SSE parser, etc.
cd frontend
npm test
```

Integration tests require `TEST_DATABASE_URL`, and the database name must be exactly `lab_agent_test`. Coverage notes: `backend/tests/COVERAGE.md`.

---

## Docs

| Doc | Content |
|-----|---------|
| [部署与运行手册](./部署与运行手册.md) | Env vars, DB bootstrap/migrations, start/stop, backup, logs, common failures |
| [frontend/README.md](./frontend/README.md) | Frontend env and common commands |

---

## Design Choices

- **Business vs Agent**: Reservation rules, idempotency, and auth stay in FastAPI services. The Agent only calls existing APIs via MCP—no second write path into the DB.
- **Writes off by default**: Avoid accidental writes in demos. Enabling write assembly still requires the HTTP channel and a frontend confirm card so the graph can pause and the UI can recover.
- **Per-user isolation**: Public `thread_id` for the client; internal checkpoint keys include the JWT user id so sessions cannot cross users.
- **Fail closed & observable**: Access logs, slow-request warnings, local traces. When the Agent is unavailable, fail closed instead of silently pretending success.

---

## Origin & Acknowledgements

The original foundation of this project is a course project by "青戈AI小栈" ([course link](https://ai.codenice.cn/free/ai-smart-lab-booking)). We thank the original author for their work. Copyright of the original code belongs to the original author, and its scope of use is governed by the original project's terms. On top of that foundation we rebuilt the business layer and added the Agent stack (LangGraph wiring, MCP tool gateway, HITL confirmation, session checkpointing and evaluation). The business rules, pages and Agent implementation in this repository are the result of that rebuild and subsequent additions.

---

## License

This project is released under the [MIT License](./LICENSE).

Copyright (c) 2026 June
