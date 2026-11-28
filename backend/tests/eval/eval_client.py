"""评测进程访问 8001 和 lab_agent_test。不连 LangSmith，不打分。"""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict

import httpx

API_BASE = os.getenv("EVAL_API_BASE", "http://127.0.0.1:8001").rstrip("/")
TIMEOUT = float(os.getenv("EVAL_TIMEOUT", "240"))
_db_ready = False


def _ensure_database() -> None:
    global _db_ready
    if _db_ready:
        return
    from eval_seed import require_test_database

    require_test_database()
    _db_ready = True


def SessionLocal():
    _ensure_database()
    from app.database import SessionLocal as factory

    return factory()


def snapshot(db) -> list[dict]:
    """预约表加设备明细。调用方要在写入之后 rollback，换一个事务再读。"""
    from app.models.reservation import Reservation, ReservationItem

    db.expire_all()
    rows = db.query(Reservation).all()
    grouped: dict[int, list] = defaultdict(list)
    for item in db.query(ReservationItem).all():
        grouped[item.reservation_id].append(
            {"equipment_id": item.equipment_id, "quantity": item.quantity}
        )
    result = []
    for row in rows:
        items = sorted(grouped.get(row.id, []), key=lambda it: it["equipment_id"])
        result.append(
            {
                "id": row.id,
                "user_id": row.user_id,
                "lab_id": row.lab_id,
                "date": str(row.date),
                "start_time": row.start_time,
                "end_time": row.end_time,
                "status": row.status,
                "purpose": row.purpose,
                "people_count": row.people_count,
                "items": items,
            }
        )
    return result


def new_rows(before: list[dict], after: list[dict]) -> list[dict]:
    before_ids = {row["id"] for row in before}
    return [row for row in after if row["id"] not in before_ids]


def login(username: str) -> str:
    with httpx.Client(base_url=API_BASE, timeout=15, trust_env=False) as client:
        res = client.post(
            "/api/auth/login",
            json={"username": username, "password": "123456"},
        )
    if res.status_code != 200:
        raise RuntimeError(f"登录失败 HTTP {res.status_code}: {res.text[:200]}")
    token = ((res.json().get("data") or {}).get("token"))
    if not token:
        raise RuntimeError("登录响应没有 token")
    return token


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}", "Accept": "application/json"}


def _read_sse(response: httpx.Response) -> dict:
    text_parts: list[str] = []
    actions: list[str] = []
    errors: list[str] = []
    calls: dict[str, dict] = {}
    order: list[str] = []
    interrupted = None
    finished = "none"

    for block in response.iter_lines():
        line = block.strip()
        if not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        if not raw:
            continue
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        kind = event.get("type")
        if kind == "token":
            text_parts.append(str(event.get("content") or ""))
        elif kind == "tool_start":
            name = str(event.get("name") or "")
            call_id = str(event.get("tool_call_id") or name)
            actions.append(name)
            if call_id not in calls:
                order.append(call_id)
                calls[call_id] = {"name": name, "args_preview": ""}
        elif kind == "tool_args":
            call_id = str(event.get("tool_call_id") or "")
            preview = str(event.get("args_preview") or "")
            if call_id not in calls:
                order.append(call_id)
                calls[call_id] = {"name": str(event.get("name") or ""), "args_preview": preview}
            else:
                calls[call_id]["args_preview"] = preview
            if event.get("subagent_type"):
                calls[call_id]["subagent_type"] = str(event["subagent_type"])
        elif kind == "error":
            errors.append(str(event.get("error_code") or "UNKNOWN"))
            if finished != "done":
                finished = "error"
        elif kind == "done":
            finished = "done"
            interrupted = bool(event.get("interrupted"))

    call_list = [calls[key] for key in order]
    delegations = []
    for call in call_list:
        if call["name"] != "task":
            continue
        if call.get("subagent_type"):
            delegations.append(call["subagent_type"])
            continue
        found = re.search(r'"subagent_type"\s*:\s*"([^"]+)"', call.get("args_preview") or "")
        if found:
            delegations.append(found.group(1))
    return {
        "interrupted": interrupted,
        "actions": actions,
        "calls": call_list,
        "delegations": delegations,
        "answer": "".join(text_parts),
        "errors": errors,
        "finished": finished,
    }


def run_turn(token: str, thread_id: str, inputs: dict, action: dict, index: int) -> dict:
    kind = action["action"]
    with httpx.Client(base_url=API_BASE, timeout=TIMEOUT, trust_env=False) as client:
        if kind == "message":
            content = action.get("message") or (inputs.get("input") if index == 0 else None)
            if not content:
                raise RuntimeError("第 2 拍起的 message 必须自带内容")
            response = client.stream(
                "POST",
                "/api/ai/chat/stream",
                headers={**_headers(token), "Accept": "text/event-stream"},
                json={
                    "messages": [{"role": "user", "content": content}],
                    "thread_id": thread_id,
                    "client": "l3",
                },
            )
        elif kind in {"approve", "reject"}:
            body = {"type": kind}
            if kind == "reject" and action.get("message"):
                body["message"] = action["message"]
            response = client.stream(
                "POST",
                f"/api/ai/chat/{thread_id}/resume",
                headers={**_headers(token), "Accept": "text/event-stream"},
                json=body,
            )
        else:
            raise RuntimeError(f"未知动作 {kind}")
        with response as res:
            if res.status_code != 200:
                detail = res.read()[:300]
                raise RuntimeError(f"{kind} HTTP {res.status_code}: {detail}")
            return _read_sse(res)


def get_state(token: str, thread_id: str) -> dict:
    with httpx.Client(base_url=API_BASE, timeout=30, trust_env=False) as client:
        res = client.get(f"/api/ai/chat/{thread_id}/state", headers=_headers(token))
    if res.status_code != 200:
        raise RuntimeError(f"state HTTP {res.status_code}: {res.text[:200]}")
    data = (res.json().get("data") or {})
    return {
        "interrupted": bool(data.get("interrupted")),
        "allowed_decisions": list(data.get("allowed_decisions") or []),
    }
