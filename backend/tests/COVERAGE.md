# 测试覆盖说明

生成命令：`pytest -q --cov=app --cov-report=term-missing`  
基线（2026-11-11）：**179 passed**，整体约 **78%** 行覆盖。不追求 100%。

## 已兜住

预约主链路、可约/培训/作息、签到签退与爽约限制、日志 caplog、一条 TestClient 冒烟（登录→可约→创建→审核→签到→签退）。

## 已知弱覆盖（可接受）

| 区域 | 说明 |
|------|------|
| `main.py` / `logging_config.py` | 启动装配；冒烟自建 app |
| `kb_service` / 真实 `config` | 测试 mock，不连向量库 |
| Agent / 部分 AI | 不打真模型 |
| `user_service`、上传、部分 lab/user 路由 | 非预约主链路 |
| 真实 MySQL 行锁 / 迁移 | 可选；并发用例仅为模拟条件更新 |

并发相关用例 docstring 已注明「不是真实 InnoDB 行锁」。
