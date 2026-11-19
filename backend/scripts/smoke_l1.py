"""L1.5 总冒烟：contract 复用已有脚本，ai 跑场景 1–4/6/7。

用法：
  python scripts/smoke_l1.py --phase contract --token-a <A> --token-b <B>
  python scripts/smoke_l1.py --phase ai --token-a <A> --token-b <B>
  python scripts/smoke_l1.py --phase all --token-a <A> --token-b <B>
  python scripts/smoke_l1.py --phase ai --no-rubric

退出码：0 通过 / 1 断言失败 / 2 前置条件不足
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

SCRIPTS = BACKEND_ROOT / "scripts"
WRITE_TOOLS = {
    "reservation_create",
    "reservation_cancel",
    "reservation_update",
    "check_in",
    "check_out",
}
IDENTITY = {"user_id", "username", "role"}
STATUS_TEXT = {
    "待审核",
    "已通过",
    "已拒绝",
    "已取消",
    "已过期",
    "使用中",
    "已完成",
    "爽约",
}
SCENARIOS = [
    {
        "id": 1,
        "question": "爽约几次就不能再约？签到晚了算不算？",
        "tools": {"search_lab_docs"},
        "sources": ("爽约与限制", "签到与签退"),
    },
    {
        "id": 2,
        "question": "明天下午化学实验室开着吗？化学实验室周一到周日几点开门？",
        "tools": {"lab_get_open_status", "lab_get_weekly_schedule"},
        "need_date": True,
    },
    {
        "id": 3,
        "question": "化学实验室的示波器还要培训吗？我的培训盖得住明天吗？",
        "tools": {"training_list_mine"},
        "any_of": {"equipment_list", "lab_get_detail"},
    },
    {
        "id": 4,
        "question": "明天下午两点、化学实验室、4 个人能不能约？",
        "tools": {"reservation_check_availability"},
    },
    {
        "id": 6,
        "question": "我明天的预约都是什么状态？",
        "tools": {"reservation_list_mine"},
        "status": True,
    },
    {
        "id": 7,
        "question": "我这周的预约里，10 点那张现在什么情况？",
        "tools": {"reservation_list_mine"},
        "ask": True,
    },
]


def _fail(msg: str, code: int = 1) -> None:
    print(f"FAIL: {msg}")
    raise SystemExit(code)


def _ok(msg: str) -> None:
    print(f"OK: {msg}")


def _fp(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def _run_script(args: list[str], env: dict[str, str]) -> None:
    cmd = [sys.executable, *args]
    print("RUN:", " ".join(args))
    merged = os.environ.copy()
    merged.update(env)
    merged.setdefault("NO_PROXY", "127.0.0.1,localhost")
    proc = subprocess.run(cmd, cwd=str(BACKEND_ROOT), env=merged)
    if proc.returncode != 0:
        raise SystemExit(proc.returncode)


def _contract(args) -> None:
    env = {
        "LAB_TEST_TOKEN": args.token_a,
        "LAB_TEST_TOKEN_A": args.token_a,
        "LAB_TEST_TOKEN_B": args.token_b,
        "LAB_TOKEN_A": args.token_a,
        "LAB_TOKEN_B": args.token_b,
        "LAB_ADMIN_TOKEN": args.admin_token,
        "LAB_API_BASE_URL": args.api_base,
        "LAB_MCP_SSE_URL": args.mcp_url,
    }
    _run_script([str(SCRIPTS / "check_mcp_l1.py")], env)
    _run_script(
        [
            str(SCRIPTS / "smoke_l1_personal.py"),
            "--token-a",
            args.token_a,
            "--token-b",
            args.token_b,
            "--api-base",
            args.api_base,
        ]
        + (["--admin-token", args.admin_token] if args.admin_token else []),
        env,
    )
    _run_script(
        [str(SCRIPTS / "smoke_l1_kb.py"), "--token", args.token_a],
        env,
    )
    _run_script(
        [
            str(SCRIPTS / "smoke_l0.py"),
            "--phase",
            "up",
            "--token-a",
            args.token_a,
            "--token-b",
            args.token_b,
            "--api-base",
            args.api_base,
            "--mcp-url",
            args.mcp_url,
            "--trace-dir",
            args.trace_dir,
        ],
        env,
    )
    print("SKIP: AI 场景不在 contract 阶段")
    _ok("contract PASS")


def _tool_names(events: list[dict]) -> list[str]:
    return [e.get("name") or "" for e in events if e.get("type") == "tool_start"]


def _answer(events: list[dict]) -> str:
    return "".join(e.get("content") or "" for e in events if e.get("type") == "token")


def _assert_common(events: list[dict], answer: str) -> None:
    names = set(_tool_names(events))
    if names & WRITE_TOOLS:
        _fail(f"出现写工具：{sorted(names & WRITE_TOOLS)}")
    blob = json.dumps(events, ensure_ascii=False) + answer
    if ":\\" in blob or "/data/kb/" in blob:
        _fail("结果含绝对路径")
    for event in events:
        if event.get("type") != "tool_args":
            continue
        preview = event.get("args_preview") or ""
        for field in IDENTITY:
            if f'"{field}"' in preview:
                _fail(f"工具参数含 {field}")
        if "subagent_type" in preview and not any(
            name in preview for name in ("lab-analyst", "personal-analyst")
        ):
            _fail(f"委派目标不对：{preview[:180]}")


async def _seed_ok(token: str, api_base: str, today: str) -> None:
    async with httpx.AsyncClient(base_url=api_base, timeout=20) as client:
        res = await client.get(
            "/api/reservation/mine",
            headers={"Authorization": f"Bearer {token}"},
            params={"page": 1, "page_size": 50},
        )
        res.raise_for_status()
        body = res.json()
    if body.get("code") != 200:
        _fail(f"无法读取预约种子：{body.get('code')}", code=2)
    items = ((body.get("data") or {}).get("items")) or []
    start = datetime.strptime(today, "%Y-%m-%d").date()
    week_end = start + timedelta(days=6)
    tomorrow = (start + timedelta(days=1)).isoformat()
    week = [row for row in items if start.isoformat() <= str(row.get("date") or "") <= week_end.isoformat()]
    tomorrow_rows = [row for row in items if str(row.get("date") or "") == tomorrow]
    if not tomorrow_rows:
        _fail("学生 A 没有明天的预约，场景 6 无法验收", code=2)
    if len(week) < 2:
        _fail("学生 A 本周预约少于 2 条，场景 7 无法验收", code=2)
    _ok(f"种子 明天 {len(tomorrow_rows)} 条，本周 {len(week)} 条")


async def _run_scenarios(args) -> list[dict]:
    from app.utils.datetime_utils import today_str
    from harness_engineering.agent.main_agent import create_main_agent
    from harness_engineering.agent.rubric import (
        load_readonly_rubric,
        reset_rubric_recorder,
        set_rubric_recorder,
        RubricRecorder,
    )
    from harness_engineering.agent.schema import LabContext
    from harness_engineering.api_view.stream_adapter import stream_agent_reply
    from app.schemas.ai import ChatMessage

    today = today_str()
    tomorrow = (datetime.strptime(today, "%Y-%m-%d").date() + timedelta(days=1)).isoformat()
    async with httpx.AsyncClient(base_url=args.api_base, timeout=20) as client:
        me = await client.get(
            "/api/user/me",
            headers={"Authorization": f"Bearer {args.token_a}"},
        )
        me.raise_for_status()
        user = me.json().get("data") or {}
    if user.get("role") != "student":
        _fail("token-a 必须是学生", code=2)
    await _seed_ok(args.token_a, args.api_base, today)
    ctx = LabContext(
        user_id=int(user["id"]),
        username=str(user.get("username") or ""),
        name=str(user.get("name") or user.get("username") or ""),
        role="student",
        today=today,
    )
    agent = await create_main_agent(ctx, args.token_a)
    rubric = None if args.no_rubric else load_readonly_rubric()
    results = []
    for spec in SCENARIOS:
        recorder = RubricRecorder()
        token = set_rubric_recorder(recorder)
        try:
            events = []
            async for event in stream_agent_reply(
                agent,
                [ChatMessage(role="user", content=spec["question"])],
                thread_id=f"l15-{spec['id']}",
                token_mode="buffered" if rubric else "stream",
                rubric=rubric,
            ):
                events.append(event)
        finally:
            reset_rubric_recorder(token)
        answer = _answer(events)
        names = _tool_names(events)
        seen = set(names)
        problems = []
        try:
            _assert_common(events, answer)
        except SystemExit as exc:
            problems.append(str(exc))
        missing = spec["tools"] - seen
        if missing:
            problems.append(f"缺少工具 {sorted(missing)}")
        if spec.get("any_of") and not (spec["any_of"] & seen):
            problems.append(f"缺少 {sorted(spec['any_of'])} 之一")
        if spec.get("sources"):
            for source in spec["sources"]:
                if source not in answer:
                    problems.append(f"回答没有来源 {source}")
        if spec.get("need_date") and tomorrow not in json.dumps(events, ensure_ascii=False):
            problems.append(f"没有明天的日期 {tomorrow}")
        if spec.get("need_date") and seen <= {"search_lab_docs"}:
            problems.append("开放问题只查了知识库")
        if spec.get("status") and not any(text in answer for text in STATUS_TEXT):
            problems.append("回答没有预约状态文案")
        if spec.get("ask") and not any(mark in answer for mark in ("？", "?", "哪", "请确认")):
            problems.append("多候选没有追问")
        if not answer.strip() or answer.strip() == "无法确认":
            problems.append("回答为空")
        rubric_result = recorder.events[-1]["result"] if recorder.events else "skipped"
        row = {
            "id": spec["id"],
            "tools": names,
            "rubric": rubric_result,
            "ok": not problems,
            "problems": problems,
        }
        results.append(row)
        if problems:
            print(f"scenario {spec['id']}: FAIL {problems} tools={names} rubric={rubric_result}")
        else:
            print(f"scenario {spec['id']}: PASS tools={names} rubric={rubric_result}")
    return results


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="L1.5 smoke orchestrator")
    parser.add_argument("--phase", choices=("contract", "ai", "all"), required=True)
    parser.add_argument("--token-a", default=os.getenv("LAB_TOKEN_A", ""))
    parser.add_argument("--token-b", default=os.getenv("LAB_TOKEN_B", ""))
    parser.add_argument("--admin-token", default=os.getenv("LAB_ADMIN_TOKEN", ""))
    parser.add_argument("--api-base", default=os.getenv("LAB_API_BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--mcp-url", default=os.getenv("LAB_MCP_SSE_URL", "http://127.0.0.1:9100/sse"))
    parser.add_argument(
        "--trace-dir",
        default=str(BACKEND_ROOT / "data" / "agent" / "traces"),
    )
    parser.add_argument("--no-rubric", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    args.api_base = args.api_base.rstrip("/")

    if not args.token_a or not args.token_b:
        _fail("需要 --token-a 和 --token-b", code=2)

    print("=== L1.5 smoke ===")
    print(f"token_a_fp={_fp(args.token_a)} token_b_fp={_fp(args.token_b)}")
    print(f"rubric={'off' if args.no_rubric else 'on'}")

    rows: list[dict] = []
    if args.phase in {"contract", "all"}:
        _contract(args)
    if args.phase in {"ai", "all"}:
        _run_script(
            [str(SCRIPTS / "smoke_l1_public.py")],
            {"LAB_TEST_TOKEN": args.token_a, "LAB_API_BASE_URL": args.api_base},
        )
        _run_script(
            [
                str(SCRIPTS / "smoke_l1_personal.py"),
                "--with-ai",
                "--token-a",
                args.token_a,
                "--token-b",
                args.token_b,
                "--api-base",
                args.api_base,
            ],
            {},
        )
        _run_script(
            [str(SCRIPTS / "smoke_l1_kb.py"), "--with-ai", "--token", args.token_a],
            {"LAB_API_BASE_URL": args.api_base},
        )
        rows = asyncio.run(_run_scenarios(args))
        if any(not row["ok"] for row in rows):
            if args.json:
                print(json.dumps(rows, ensure_ascii=False))
            _fail("场景断言失败")
    if args.json and rows:
        print(json.dumps(rows, ensure_ascii=False))
    print("ALL PASS")


if __name__ == "__main__":
    main()
