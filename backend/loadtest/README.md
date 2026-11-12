# 压测基线

测的是当前系统在 100 并发下的速度。这一轮不改扫描 SQL、连接池、worker 数，也不改成异步。同一套场景跑 3 次，三次放在一起看。

本机同时跑服务、MySQL 和 Locust。数字只说明这台机器，不是上线指标。AI 接口不在这轮里。

业务拒绝和系统失败分开看。Locust 的 Failures 里：

- `business:` 开头是规则拒绝，例如时段冲突、状态已变化、签到已过点。HTTP 仍是 200。
- `system:` 开头是连不上、超时或 HTTP 5xx。

## 准备

在 `backend` 目录，当前 conda 环境里装一次 Locust：

```powershell
conda run -n lab-agent python -m pip install -r requirements-load.txt
```

造数据只打 `lab_agent_test`。`TEST_DATABASE_URL` 用集成测试那条，库名必须是 `lab_agent_test`。脚本会清空这个库的业务表。不要把开发库地址传进来。

```powershell
$env:TEST_DATABASE_URL = "<lab_agent_test 的连接串>"
conda run -n lab-agent python -m loadtest.seed
```

签到窗口大约 15 分钟。过点之后签到会变成业务拒绝，三次都要测签到的话，每次开跑前重新执行 seed。

## 起服务

只给这一次进程换库，不改 `backend/.env`。一个 worker，不要加 `--reload`，也不要改连接池。

```powershell
$env:HF_HUB_OFFLINE = "1"
$env:DATABASE_URL = "<和上面 TEST_DATABASE_URL 相同>"
conda run -n lab-agent --no-capture-output python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

## 打三轮

另开一个终端，工作目录仍是 `backend`。

```powershell
New-Item -ItemType Directory -Force -Path loadtest\results
conda run -n lab-agent locust -f loadtest/locustfile.py --headless -u 100 -r 20 -t 60s --host http://127.0.0.1:8000 --csv loadtest/results/run1
conda run -n lab-agent locust -f loadtest/locustfile.py --headless -u 100 -r 20 -t 60s --host http://127.0.0.1:8000 --csv loadtest/results/run2
conda run -n lab-agent locust -f loadtest/locustfile.py --headless -u 100 -r 20 -t 60s --host http://127.0.0.1:8000 --csv loadtest/results/run3
```

`-u 100` 是 100 个并发用户，大约 90 个学生、10 个管理员。学生打登录、可约、创建、列表、签到、签退。管理员打登录，并审核待审核列表里的第一条。

跑完把 `loadtest/results/run1_stats.csv`（以及 run2、run3）留着。报告要的是每条接口的请求数、失败数、平均响应、P50、P95、P99。`business:` 和 `system:` 分开数。同时记下这台机器的 CPU、内存、MySQL 版本、worker 数（这次是 1）和连接池（这次是默认，没有在代码里改）。
