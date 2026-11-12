"""100 并发基线。只打现有接口，不改连接池、扫描 SQL 或异步。

业务拒绝（HTTP 200 且 body.code 不是 200）记成 business:消息。
连接失败、超时、HTTP 5xx 记成 system:状态码。
两类在 Locust 的 Failures 里分开，不要混成一个错误率。

先运行 python -m loadtest.seed，再对本机已经起来的服务执行 locust。
"""

import json
import threading
from datetime import datetime, timedelta
from pathlib import Path

from locust import HttpUser, between, task

_FIXTURE_PATH = Path(__file__).with_name("fixtures.json")
if not _FIXTURE_PATH.exists():
    raise SystemExit(
        "缺少 loadtest/fixtures.json。先在 backend 目录执行 python -m loadtest.seed"
    )
FIXTURES = json.loads(_FIXTURE_PATH.read_text(encoding="utf-8"))
_assign_lock = threading.Lock()
_assign_index = 0


def _take_student() -> dict:
    global _assign_index
    students = FIXTURES["students"]
    with _assign_lock:
        student = students[_assign_index % len(students)]
        _assign_index += 1
        return student


def _classify(response):
    """成功必须显式标记。业务拒绝和系统失败用不同前缀。"""
    if response.status_code == 0 or response.status_code >= 500:
        response.failure(f"system:{response.status_code}")
        return None
    try:
        body = response.json()
    except ValueError:
        response.failure("system:bad-json")
        return None
    if body.get("code") == 200:
        response.success()
        return body
    message = str(body.get("message") or "")[:40]
    response.failure(f"business:{message}")
    return body


def _slot(seq: int) -> tuple[str, str, str]:
    """每个用户按 30 分钟往后排，避免自己的时段叠在一起。跨过零点就改到第二天上午。"""
    base = datetime.fromisoformat(FIXTURES["create_base"])
    start = base + timedelta(minutes=30 * seq)
    end = start + timedelta(minutes=30)
    if start.date() != end.date():
        start = datetime.combine(start.date() + timedelta(days=1), datetime.min.time())
        start = start.replace(hour=9)
        end = start + timedelta(minutes=30)
    return (
        start.strftime("%Y-%m-%d"),
        start.strftime("%H:%M"),
        end.strftime("%H:%M"),
    )


class _LoginUser(HttpUser):
    abstract = True
    wait_time = between(0.1, 0.3)

    def _login(self, username: str) -> None:
        with self.client.post(
            "/api/auth/login",
            json={"username": username, "password": FIXTURES["password"]},
            name="/api/auth/login",
            catch_response=True,
        ) as response:
            body = _classify(response)
        token = ((body or {}).get("data") or {}).get("token")
        if token:
            self.client.headers["Authorization"] = f"Bearer {token}"


class StudentUser(_LoginUser):
    weight = 9

    def on_start(self) -> None:
        self.account = _take_student()
        self.create_seq = 0
        self._login(self.account["username"])

    @task(1)
    def login(self) -> None:
        self._login(self.account["username"])

    @task(5)
    def availability(self) -> None:
        date, start, end = _slot(self.create_seq)
        lab_id = FIXTURES["lab_ids"][self.create_seq % len(FIXTURES["lab_ids"])]
        with self.client.get(
            "/api/reservation/availability",
            params={
                "date": date,
                "start_time": start,
                "end_time": end,
                "people_count": 1,
                "lab_id": lab_id,
            },
            name="/api/reservation/availability",
            catch_response=True,
        ) as response:
            _classify(response)

    @task(3)
    def create(self) -> None:
        date, start, end = _slot(self.create_seq)
        self.create_seq += 1
        lab_id = FIXTURES["lab_ids"][self.create_seq % len(FIXTURES["lab_ids"])]
        with self.client.post(
            "/api/reservation",
            json={
                "lab_id": lab_id,
                "date": date,
                "start_time": start,
                "end_time": end,
                "purpose": "personal",
                "people_count": 1,
            },
            name="/api/reservation",
            catch_response=True,
        ) as response:
            _classify(response)

    @task(3)
    def reservation_list(self) -> None:
        with self.client.get(
            "/api/reservation/list",
            params={"page": 1, "page_size": 10},
            name="/api/reservation/list",
            catch_response=True,
        ) as response:
            _classify(response)

    @task(1)
    def check_in(self) -> None:
        with self.client.put(
            f"/api/reservation/{self.account['check_in_id']}/check-in",
            name="/api/reservation/[id]/check-in",
            catch_response=True,
        ) as response:
            _classify(response)

    @task(1)
    def check_out(self) -> None:
        with self.client.put(
            f"/api/reservation/{self.account['check_out_id']}/check-out",
            json={"usage_note": "loadtest"},
            name="/api/reservation/[id]/check-out",
            catch_response=True,
        ) as response:
            _classify(response)


class AdminUser(_LoginUser):
    weight = 1

    def on_start(self) -> None:
        self._login(FIXTURES["admin"]["username"])

    @task(1)
    def login(self) -> None:
        self._login(FIXTURES["admin"]["username"])

    @task(2)
    def audit_one_pending(self) -> None:
        with self.client.get(
            "/api/reservation/list",
            params={"page": 1, "page_size": 20, "status": 0},
            name="/api/reservation/list",
            catch_response=True,
        ) as response:
            body = _classify(response)
        rows = ((body or {}).get("data") or {}).get("list") or []
        if not rows:
            return
        reservation_id = rows[0]["id"]
        with self.client.put(
            f"/api/reservation/{reservation_id}/audit",
            json={"status": 1},
            name="/api/reservation/[id]/audit",
            catch_response=True,
        ) as response:
            _classify(response)
