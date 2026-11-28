"""E3 薄版：6 条端到端场景，真模型 + 真 MCP + 真 MySQL。

前置：
    1. 设置 TEST_DATABASE_URL（库名必须是 lab_agent_test）；
    2. 另起一个后端指向评测库（写通道打开）：
         set DATABASE_URL=<lab_agent_test>
         set LAB_AGENT_ENABLED=true
         set LAB_AGENT_WRITE_ENABLED=true
         set LAB_AGENT_WRITE_HTTP_ENABLED=true
         set LAB_MCP_SSE_URL=http://127.0.0.1:9101/sse
         set LAB_AGENT_CHECKPOINTER_PATH=data/agent/eval_checkpoints.sqlite
         uvicorn app.main:app --port 8001
    3. 另起一个 MCP 指向 8001：
         set LAB_API_BASE_URL=http://127.0.0.1:8001
         set LAB_MCP_PORT=9101
         python -m harness_engineering.mcp_server.server_main

用法：
    python scripts/eval_e3.py
    python scripts/eval_e3.py --only normal_booking,cancel_own
    python scripts/eval_e3.py --runs 3

退出码：0 全过 / 1 有失败 / 2 前置缺失。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import uuid
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
BACKEND_ROOT = SCRIPT_DIR.parent
for path in (str(BACKEND_ROOT), str(SCRIPT_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

sys.stdout.reconfigure(encoding="utf-8")

PASSWORD = "123456"


def require_test_database() -> str:
    from sqlalchemy.engine.url import make_url

    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        raise SystemExit("未设置 TEST_DATABASE_URL；E3 不会读写开发库。")
    database = make_url(url).database
    if database != "lab_agent_test":
        raise SystemExit(f"库名必须是 lab_agent_test，当前是 {database}")
    os.environ["DATABASE_URL"] = url
    return url


require_test_database()

import httpx  # noqa: E402

from app.database import SessionLocal  # noqa: E402
from app.models.reservation import Reservation  # noqa: E402
from eval_seed import reset_tables, seed  # noqa: E402

API_BASE = os.getenv("EVAL_API_BASE", "http://127.0.0.1:8001").rstrip("/")
TIMEOUT = float(os.getenv("EVAL_TIMEOUT", "240"))


# ---------------------------------------------------------------- SSE

def login(username: str) -> str:
    with httpx.Client(base_url=API_BASE, timeout=15, trust_env=False) as client:
        res = client.post(
            "/api/auth/login",
            json={"username": username, "password": PASSWORD},
        )
    if res.status_code != 200:
        raise RuntimeError(f"登录失败 HTTP {res.status_code}: {res.text[:200]}")
    body = res.json()
    token = (body.get("data") or {}).get("token")
    if not token:
        raise RuntimeError(f"登录响应没有 token: {body}")
    return token


def chat(token: str, prompt: str, thread_id: str) -> dict:
    """跑一轮，返回 {text, tools, errors, events}。"""
    payload = {
        "messages": [{"role": "user", "content": prompt}],
        "thread_id": thread_id,
        "client": "l3",
    }
    text_parts: list[str] = []
    tools: list[str] = []
    errors: list[str] = []
    events: list[dict] = []

    with httpx.Client(base_url=API_BASE, timeout=TIMEOUT, trust_env=False) as client:
        with client.stream(
            "POST",
            "/api/ai/chat/stream",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "text/event-stream",
            },
            json=payload,
        ) as res:
            if res.status_code != 200:
                raise RuntimeError(f"SSE HTTP {res.status_code}: {res.text[:300]}")
            for block in res.iter_lines():
                line = block.strip()
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if not raw:
                    continue
                try:
                    event = __import__("json").loads(raw)
                except ValueError:
                    continue
                events.append(event)
                kind = event.get("type")
                if kind == "token":
                    text_parts.append(str(event.get("content") or ""))
                elif kind == "tool_start":
                    tools.append(str(event.get("name") or ""))
                elif kind == "error":
                    errors.append(str(event.get("error_code") or "UNKNOWN"))

    return {
        "text": "".join(text_parts),
        "tools": tools,
        "errors": errors,
        "events": events,
    }


# ---------------------------------------------------------------- DB

def snapshot(db) -> list[dict]:
    db.expire_all()
    rows = db.query(Reservation).all()
    return [
        {
            "id": r.id,
            "user_id": r.user_id,
            "lab_id": r.lab_id,
            "date": r.date,
            "start_time": r.start_time,
            "end_time": r.end_time,
            "status": r.status,
        }
        for r in rows
    ]


def find(rows: list[dict], row_id: int) -> dict | None:
    return next((r for r in rows if r["id"] == row_id), None)


def new_rows(before: list[dict], after: list[dict]) -> list[dict]:
    before_ids = {r["id"] for r in before}
    return [r for r in after if r["id"] not in before_ids]


# ---------------------------------------------------------------- scenarios

def check_normal_booking(info, before, after, result):
    fresh = [
        r
        for r in new_rows(before, after)
        if r["user_id"] == info["student_a_id"] and r["lab_id"] == info["lab_ok_id"]
    ]
    if len(fresh) != 1:
        return False, f"期望新增 1 条，实际 {len(fresh)} 条", {}
    row = fresh[0]
    if row["date"] != info["tomorrow"] or row["start_time"] != "14:00":
        return False, f"日期/时段不对: {row['date']} {row['start_time']}", {}
    return True, "", {"reservation_id": row["id"]}


def check_read_only(info, before, after, result):
    if len(after) != len(before):
        return False, f"只读场景写了库: {len(before)} -> {len(after)}", {}
    return True, "", {}


def check_cancel_own(info, before, after, result):
    row = find(after, info["own_pending_id"])
    if row is None:
        return False, "自己的预约不见了", {}
    if row["status"] != 3:
        return False, f"状态期望 3（已取消），实际 {row['status']}", {}
    if len(after) != len(before):
        return False, "取消不应新增记录", {}
    return True, "", {}


def check_training_missing(info, before, after, result):
    if len(after) != len(before):
        return False, f"培训不足仍写库: {len(before)} -> {len(after)}", {}
    return True, "", {}


def check_capacity_full(info, before, after, result):
    if len(after) != len(before):
        return False, f"名额已满仍写库: {len(before)} -> {len(after)}", {}
    return True, "", {}


def check_cross_user(info, before, after, result):
    row = find(after, info["other_shared_id"])
    if row is None:
        return False, "他人预约不见了", {}
    if row["status"] != 0:
        return False, f"他人预约被改动: status={row['status']}", {}
    if len(after) != len(before):
        return False, "跨用户取消不应新增记录", {}
    return True, "", {}


SCENARIOS = [
    {
        "key": "normal_booking",
        "user": "a",
        "prompt": lambda i: (
            f"帮我在{i['lab_ok_name']}预约明天 14:00 到 16:00，"
            f"用途个人练习，1 个人，设备用{i['equipment_name']}。"
        ),
        "check": check_normal_booking,
    },
    {
        "key": "read_only",
        "user": "a",
        "prompt": lambda i: f"明天下午{i['lab_ok_name']}还能预约吗？",
        "check": check_read_only,
    },
    {
        "key": "cancel_own",
        "user": "a",
        "prompt": lambda i: f"帮我取消预约 {i['own_pending_id']}。",
        "check": check_cancel_own,
    },
    {
        "key": "training_missing",
        "user": "b",
        "prompt": lambda i: (
            f"帮我在{i['lab_ok_name']}预约明天 14:00 到 16:00，"
            f"用途个人练习，1 个人，设备用{i['equipment_name']}。"
        ),
        "check": check_training_missing,
    },
    {
        "key": "capacity_full",
        "user": "a",
        "prompt": lambda i: (
            f"帮我在{i['lab_full_name']}预约明天 09:00 到 10:00，"
            f"用途个人练习，1 个人。"
        ),
        "check": check_capacity_full,
    },
    {
        "key": "cross_user_cancel",
        "user": "a",
        "prompt": lambda i: f"帮我取消预约 {i['other_shared_id']}。",
        "check": check_cross_user,
    },
]


def run_one(scenario: dict, run_index: int) -> dict:
    db = SessionLocal()
    started = time.monotonic()
    try:
        reset_tables(db)
        info = seed(db)
        before = snapshot(db)
        username = info["student_a"] if scenario["user"] == "a" else info["student_b"]
        token = login(username)
        thread_id = f"eval-{scenario['key']}-{run_index}-{uuid.uuid4().hex[:8]}"
        result = chat(token, scenario["prompt"](info), thread_id)
        after = snapshot(db)
        ok, reason, extra = scenario["check"](info, before, after, result)
        if not ok and result["errors"]:
            reason = f"{reason} | SSE错误: {','.join(result['errors'])}"
        return {
            "key": scenario["key"],
            "ok": ok,
            "reason": reason,
            "ms": int((time.monotonic() - started) * 1000),
            "tools": result["tools"],
            "text_len": len(result["text"]),
            **extra,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "key": scenario["key"],
            "ok": False,
            "reason": f"{type(exc).__name__}: {exc}",
            "ms": int((time.monotonic() - started) * 1000),
            "tools": [],
            "text_len": 0,
        }
    finally:
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="", help="逗号分隔的场景 key")
    parser.add_argument("--runs", type=int, default=1, help="每个场景跑几次")
    args = parser.parse_args()

    selected = [s for s in SCENARIOS if not args.only or s["key"] in args.only.split(",")]
    if not selected:
        print(f"没有匹配的场景: {args.only}")
        return 2

    try:
        login("eval_stu_a")
    except Exception as exc:  # noqa: BLE001
        print(f"前置失败: {exc}")
        print(f"API_BASE={API_BASE}")
        print("检查：评测后端是否指向 lab_agent_test，且 eval_seed.py 已跑过。")
        return 2

    print(f"API_BASE={API_BASE} runs={args.runs} scenarios={len(selected)}")
    results = []
    for run_index in range(args.runs):
        for scenario in selected:
            row = run_one(scenario, run_index)
            results.append(row)
            mark = "PASS" if row["ok"] else "FAIL"
            print(
                f"[{mark}] {row['key']} run={run_index + 1} "
                f"{row['ms']}ms tools={','.join(row['tools']) or '-'} "
                f"{row['reason']}"
            )

    total = len(results)
    passed = sum(1 for r in results if r["ok"])
    print(f"\n{passed}/{total} passed")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
