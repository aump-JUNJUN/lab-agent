"""L0.4 端到端验收：真实后端 SSE 事件链。

用法：
  set LAB_TEST_TOKEN=...
  set LAB_AGENT_ENABLED=true   # 后端进程需已打开
  python scripts/check_agent_chat.py
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

API_BASE = os.getenv("LAB_API_BASE_URL", "http://127.0.0.1:8000").rstrip("/")


def _fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def _parse_sse_chunks(text: str) -> list[dict]:
    events = []
    for block in text.split("\n\n"):
        line = next(
            (ln.strip() for ln in block.split("\n") if ln.strip().startswith("data:")),
            None,
        )
        if not line:
            continue
        events.append(json.loads(line[5:].strip()))
    return events


def main() -> int:
    token = os.getenv("LAB_TEST_TOKEN", "").strip()
    if not token:
        print("FAIL: set LAB_TEST_TOKEN")
        return 1

    print(f"API_BASE={API_BASE}")
    print(f"token_fp={_fingerprint(token)}")

    payload = {
        "messages": [
            {"role": "user", "content": "今天有哪些实验室开放？"}
        ]
    }
    with httpx.Client(base_url=API_BASE, timeout=120.0) as client:
        with client.stream(
            "POST",
            "/api/ai/chat/stream",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "text/event-stream",
            },
            json=payload,
        ) as res:
            if res.status_code == 401:
                print("FAIL: HTTP 401")
                return 1
            if res.status_code != 200:
                print(f"FAIL: HTTP {res.status_code}")
                return 1
            body = "".join(res.iter_text())

    # 原始 token 不得出现在响应里
    if token in body:
        print("FAIL: raw token leaked in SSE body")
        return 1

    events = _parse_sse_chunks(body)
    types = [e.get("type") for e in events]
    print("EVENT_TYPES", types)

    if not types or types[0] != "status":
        print("FAIL: first event should be status")
        return 1
    if "error" in types and "done" not in types:
        print("FAIL/INFO: stream ended with error:", events[-1])
        return 1
    if types[-1] != "done":
        print("FAIL: last event should be done")
        return 1
    if not any(t == "token" for t in types):
        print("FAIL: missing token events")
        return 1

    # 工具步骤尽量出现（子图事件取决于运行时）
    tool_names = [
        e.get("name") for e in events if e.get("type") in {"tool_start", "tool_end"}
    ]
    print("TOOL_NAMES", tool_names)

    print("PASS: check_agent_chat")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
