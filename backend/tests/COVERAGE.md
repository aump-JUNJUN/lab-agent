# 测试覆盖说明

生成命令：`pytest -q --cov=app --cov-report=term-missing`  
基线（2026-11-11）：**179 passed**，整体约 **78%** 行覆盖。不追求 100%。

L2.7 定向补测（2026-11-24）：`tests/harness/test_interrupts|stream_adapter|sse_contract|trace_recorder|thread_locks|l2_pending_writes|l2_unknown_result` + `tests/api/test_l2_stream|test_l2_thread_isolation` → **全绿**（约 150+ 用例量级，含既有 harness）。不替代真实 LLM/`smoke_l2 --phase ai`。

L3.7 收口验证（2026-11-25）：
- 契约检查：`python -m scripts.check_l3_contract` → PASS（8/8）；
- 确定性回归：`pytest -q tests/harness tests/api` → PASS（411）；回修 L2 stream/isolation 夹具补 `client:"l3"`；
- 前端：`npm test`（69）、`npm run build` → PASS；
- 真实链路：`smoke_l2 --phase ai/restart` → SKIP（需 token/MCP/写开关）；
- 覆盖缺口：P0 真实写入、浏览器 22 条、开关回滚演练仍依赖测试环境手工取证。
不替代 P0 真实写入与浏览器验收。详见 `文档类内容/.../L3验收记录.md`。

## 已兜住

预约主链路、可约/培训/作息、签到签退与爽约限制、日志 caplog、一条 TestClient 冒烟（登录→可约→创建→审核→签到→签退）。

L2 协议层：interrupt 归一化 / TTL / resume Command、SSE `interrupt`+`done.interrupted`、thread 锁、pending_writes 真 SQLite、写结果兜底、`/resume` `/state` 门禁与 A/B 隔离。

## 已知弱覆盖（可接受）

| 区域 | 说明 |
|------|------|
| `main.py` / `logging_config.py` | 启动装配；冒烟自建 app |
| `kb_service` / 真实 `config` | 测试 mock，不连向量库 |
| Agent / 部分 AI | 不打真模型；L2 写入端到端靠 smoke ai（常 SKIP） |
| `user_service`、上传、部分 lab/user 路由 | 非预约主链路 |
| 真实 MySQL 行锁 / 迁移 | 可选；并发用例仅为模拟条件更新 |
| MCP 契约 / 完整 seed | 依赖 `LAB_TEST_TOKEN` 与测试库种子 |

并发相关用例 docstring 已注明「不是真实 InnoDB 行锁」。
