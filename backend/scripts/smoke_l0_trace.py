"""L0.6 trace 冒烟：真实 API 上一轮成功/401/admin，核对 JSONL。

用法：
  python scripts/smoke_l0_trace.py --token <学生JWT> [--admin-token ...]
      [--check-cancel] [--expect-error-code UPSTREAM_UNAVAILABLE]
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PUBLIC_TOOLS = {"lab_list", "lab_get_today"}


def _fail(msg: str, code: int = 1) -> None:
    print(f"FAIL: {msg}")
    raise SystemExit(code)


def _ok(msg: str) -> None:
    print(f"OK: {msg}")


def _lines(trace_dir: Path) -> list[dict]:
    rows = []
    if not trace_dir.exists():
        return rows
    for path in sorted(trace_dir.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _parse_sse(body: str) -> list[dict]:
    events = []
    for block in body.split("\n\n"):
        for line in block.split("\n"):
            if line.startswith("data:"):
                events.append(json.loads(line[5:].strip()))
    return events


def _ask(client: httpx.Client, token: str, text: str) -> str:
    with client.stream(
        "POST",
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={"messages": [{"role": "user", "content": text}]},
    ) as res:
        if "text/event-stream" not in res.headers.get("content-type", ""):
            _fail(
                f"学生 SSE 未开启：{res.status_code} {res.read()[:200]!r}",
                code=2,
            )
        return "".join(res.iter_text())


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--token", required=True)
    parser.add_argument("--admin-token", default="")
    parser.add_argument("--api-base", default="http://127.0.0.1:8000")
    parser.add_argument(
        "--trace-dir",
        default=str(BACKEND_ROOT / "data" / "agent" / "traces"),
    )
    parser.add_argument("--check-cancel", action="store_true")
    parser.add_argument("--expect-error-code", default="")
    args = parser.parse_args(argv)
    base = args.api_base.rstrip("/")
    trace_dir = Path(args.trace_dir)
    try:
        trace_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        _fail(f"trace 目录不可用：{exc}", code=2)

    try:
        with httpx.Client(base_url=base, timeout=60.0) as client:
            me = client.get(
                "/api/user/me",
                headers={"Authorization": f"Bearer {args.token}"},
            )
            body = me.json() if me.headers.get("content-type", "").startswith("application/json") else {}
            if me.status_code == 401 or body.get("code") == 401:
                _fail("学生 token 无效", code=2)
            if me.status_code != 200 or body.get("code") != 200:
                _fail(f"无法确认学生身份：{me.status_code} {me.text[:200]}", code=2)
            payload = body.get("data") or {}
            user_id = payload.get("id")
            username = payload.get("username")
            if user_id is None or not username:
                _fail(f"无法从 /api/user/me 识别用户：{me.text[:200]}", code=2)

            before = len(_lines(trace_dir))
            no_auth = client.post(
                "/api/ai/chat/stream",
                json={"messages": [{"role": "user", "content": "hi"}]},
            )
            if no_auth.status_code != 401:
                _fail(f"无 token 期望 401，得到 {no_auth.status_code}")
            if len(_lines(trace_dir)) != before:
                _fail("无 token 不应新增 trace")
            _ok("无 token 不写 trace")

            if args.admin_token:
                admin = client.post(
                    "/api/ai/chat/stream",
                    headers={"Authorization": f"Bearer {args.admin_token}"},
                    json={"messages": [{"role": "user", "content": "hi"}]},
                )
                if "text/event-stream" in admin.headers.get("content-type", ""):
                    _fail("admin 不应进入 SSE")
                if admin.json().get("code") != 403:
                    _fail(f"admin 期望 403，得到 {admin.text[:200]}")
                if len(_lines(trace_dir)) != before:
                    _fail("admin 不应新增 trace")
                _ok("admin 不写 trace")

            if args.expect_error_code:
                body = _ask(client, args.token, "现在有哪些实验室")
                events = _parse_sse(body)
                if any(e.get("type") == "done" for e in events):
                    _fail("故障轮次不应出现 done")
                if not any(
                    e.get("error_code") == args.expect_error_code for e in events
                ):
                    _fail(f"SSE 未出现 {args.expect_error_code}：{events[-3:]}")
                time.sleep(0.5)
                matched = [
                    r
                    for r in _lines(trace_dir)
                    if r.get("user_id") == user_id
                    and r.get("error", {})
                    and r["error"].get("code") == args.expect_error_code
                ]
                if not matched:
                    _fail(f"trace 没有 error.code={args.expect_error_code}")
                rec = matched[-1]
                if rec.get("outcome") != "error":
                    _fail(f"outcome={rec.get('outcome')}")
                if any(c.get("status") == "done" for c in rec.get("tool_calls") or []):
                    _fail("故障轮次不应有成功的工具结果")
                _ok(f"故障轮次 outcome=error code={args.expect_error_code}")
                print("ALL PASS")
                return

            body = _ask(client, args.token, "现在有哪些实验室")
            events = _parse_sse(body)
            done = [e for e in events if e.get("type") == "done"]
            if not done:
                _fail(f"没有 done：{events[-3:]}")
            thread_id = done[-1]["thread_id"]
            matched = [r for r in _lines(trace_dir) if r.get("thread_id") == thread_id]
            if len(matched) != 1:
                _fail(f"期望恰好一行 thread_id={thread_id}，得到 {len(matched)}")
            rec = matched[0]
            if rec.get("user_id") != user_id or rec.get("username") != username:
                _fail("trace 用户与 token 不一致")
            if rec.get("input_messages", [{}])[-1].get("content") != "现在有哪些实验室":
                _fail("input_messages 不是本次问题")
            names = [c.get("name") for c in rec.get("tool_calls") or []]
            if not names or any(name not in PUBLIC_TOOLS for name in names):
                _fail(f"tool_calls 应是非空公共工具，得到 {names}")
            if rec.get("outcome") != "success" or rec.get("error") is not None:
                _fail(f"outcome={rec.get('outcome')} error={rec.get('error')}")
            if not rec.get("duration_ms") or rec.get("token_emitted") is not True:
                _fail("duration_ms / token_emitted 不符合成功轮次")
            blob = json.dumps(rec, ensure_ascii=False)
            if "Bearer " in blob or "eyJ" in blob or "Authorization" in blob:
                _fail("trace 含凭证")
            _ok(
                f"成功轮次已落盘 outcome=success tools={names}"
            )

            if args.check_cancel:
                seen = {r.get("request_id") for r in _lines(trace_dir)}
                with client.stream(
                    "POST",
                    "/api/ai/chat/stream",
                    headers={"Authorization": f"Bearer {args.token}"},
                    json={"messages": [{"role": "user", "content": "取消这一轮"}]},
                ) as res:
                    for line in res.iter_lines():
                        if not line.startswith("data:"):
                            continue
                        event = json.loads(line[5:].strip())
                        if event.get("type") == "done":
                            _fail("取消检查读到了 done")
                        if event.get("type") == "status":
                            break
                deadline = time.monotonic() + 3
                cancelled = None
                while time.monotonic() < deadline:
                    fresh = [
                        r
                        for r in _lines(trace_dir)
                        if r.get("request_id") not in seen
                        and r.get("user_id") == user_id
                    ]
                    if fresh:
                        cancelled = fresh[-1]
                        if cancelled.get("outcome") == "cancelled":
                            break
                    time.sleep(0.2)
                if cancelled is None or cancelled.get("outcome") != "cancelled":
                    _fail(f"取消后未看到 outcome=cancelled：{cancelled}")
                _ok("客户端断开记为 cancelled")
    except httpx.HTTPError as exc:
        _fail(f"API 不可用：{exc}", code=2)

    print("ALL PASS")


if __name__ == "__main__":
    main()
