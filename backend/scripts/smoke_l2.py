"""L2.7 总冒烟：contract / seed / ai / restart / unknown。

用法：
  python -m scripts.smoke_l2 --phase contract
  python -m scripts.smoke_l2 --phase unknown
  python -m scripts.smoke_l2 --phase seed
  python -m scripts.smoke_l2 --phase ai --token-a <A> --token-b <B>
  python -m scripts.smoke_l2 --phase restart --stage pause --token-a <A>
  python -m scripts.smoke_l2 --phase restart --stage resume --token-a <A>
  python -m scripts.smoke_l2 --phase all --token-a <A> --token-b <B>

退出码：0 通过 / 1 断言失败 / 2 前置条件不足
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

SCRIPTS = BACKEND_ROOT / "scripts"
DEFAULT_STATE = BACKEND_ROOT / "data" / "agent" / "smoke_l2_state.json"


def _emit(phase: str, scenario: str, ok: bool, **extra) -> None:
    row = {"phase": phase, "scenario": scenario, "ok": ok, "error": None}
    row.update(extra)
    # 禁止落 token / summary 正文 / checkpoint_key
    for bad in ("token", "summary", "checkpoint_key", "password"):
        row.pop(bad, None)
    print(json.dumps(row, ensure_ascii=False))


def _run_mod(module: str, env: dict | None = None) -> int:
    cmd = [sys.executable, "-m", module]
    merged = os.environ.copy()
    if env:
        merged.update(env)
    proc = subprocess.run(cmd, cwd=str(BACKEND_ROOT), env=merged)
    return proc.returncode


def phase_contract() -> int:
    """装配 + MCP 契约 + saver。缺前置 → 2。"""
    rc = _run_mod("scripts.check_l2_hitl")
    _emit("contract", "check_l2_hitl", rc == 0, exit_code=rc)
    if rc != 0:
        return 1 if rc == 1 else 2

    # MCP 契约需要 token/种子；没有就 SKIP（退出 2），不伪造通过。
    if not os.getenv("LAB_TEST_TOKEN"):
        _emit(
            "contract",
            "check_mcp_l2",
            False,
            exit_code=2,
            skip_reason="missing LAB_TEST_TOKEN",
        )
        mcp_rc = 2
    else:
        mcp_rc = _run_mod("scripts.check_mcp_l2")
        _emit("contract", "check_mcp_l2", mcp_rc == 0, exit_code=mcp_rc)

    cp_path = str(BACKEND_ROOT / "data" / "agent" / "smoke_l2_checkpoints.sqlite")
    cp_rc = _run_mod(
        "scripts.smoke_l2_checkpointer",
        env={
            "LAB_AGENT_CHECKPOINTER_ENABLED": "true",
            "LAB_AGENT_CHECKPOINTER_PATH": cp_path,
        },
    )
    _emit("contract", "smoke_l2_checkpointer", cp_rc == 0, exit_code=cp_rc)

    if cp_rc != 0:
        return 1
    if mcp_rc == 2:
        return 2
    if mcp_rc != 0:
        return 1
    return 0


def phase_unknown(*, live: bool = False) -> int:
    """确定性：提示词 + 兜底 + 合成流。live 需额外前置。"""
    from harness_engineering.agent.subagents.loader import load_subagent_configs
    from harness_engineering.api_view.interrupts import write_fallback_text

    configs = load_subagent_configs(write_enabled=True)
    clerk = next(c for c in configs if c.get("name") == "reservation-clerk")
    prompt = clerk["system_prompt"]
    ok_prompt = (
        "WRITE_RESULT_UNKNOWN" in prompt
        and "reservation_list_mine" in prompt
        and ("不得直接说成功" in prompt or "禁止说成功" in prompt)
        and ("不得自动重试" in prompt or "禁止自动重试" in prompt)
    )
    _emit("unknown", "prompt_contract", ok_prompt)
    if not ok_prompt:
        return 1

    text = write_fallback_text(
        [
            {
                "name": "reservation_create",
                "ok": False,
                "error_code": "WRITE_RESULT_UNKNOWN",
                "src": {},
            }
        ]
    )
    ok_fb = "结果未知" in text and "成功" not in text
    _emit("unknown", "write_fallback", ok_fb)
    if not ok_fb:
        return 1

    # 合成流：WRITE_RESULT_UNKNOWN 不致命
    import asyncio
    import json as _json

    from langchain_core.messages import AIMessage, ToolMessage
    from harness_engineering.api_view import stream_adapter as sa

    async def agen():
        yield (
            (),
            "messages",
            (
                ToolMessage(
                    content=_json.dumps(
                        {"error_code": "WRITE_RESULT_UNKNOWN", "message": "未知"},
                        ensure_ascii=False,
                    ),
                    name="reservation_create",
                    tool_call_id="c1",
                ),
                {},
            ),
        )
        yield (
            (),
            "messages",
            (
                AIMessage(content="请先核对。"),
                {"langgraph_checkpoint_ns": "", "langgraph_node": "model"},
            ),
        )

    async def collect():
        out = []
        async for item in sa.adapt_graph_stream(agen(), thread_id="smoke"):
            out.append(item)
        return out

    out = asyncio.run(collect())
    ok_stream = not any(e.get("type") == "error" for e in out) and any(
        e.get("type") == "token" for e in out
    )
    _emit("unknown", "adapter_stream", ok_stream)
    if not ok_stream:
        return 1

    if live:
        _emit(
            "unknown",
            "live_llm",
            False,
            exit_code=2,
            skip_reason="live-unknown 需可控 fake MCP + LLM，本环境未接",
        )
        return 2
    return 0


def _assert_test_db() -> None:
    from app.config import settings

    url = settings.DATABASE_URL or ""
    if url.startswith("mysql") and not os.getenv("LAB_SMOKE_ALLOW_PROD"):
        print("REFUSE production-like mysql without LAB_SMOKE_ALLOW_PROD")
        raise SystemExit(2)
    if "test" not in url and not os.getenv("LAB_SMOKE_ALLOW_NON_TEST"):
        # sqlite 内存/文件测试库放行；其它需显式允许
        if not url.startswith("sqlite"):
            print("REFUSE non-test DATABASE_URL without LAB_SMOKE_ALLOW_NON_TEST")
            raise SystemExit(2)


def phase_seed(state_file: Path) -> int:
    """可重复写入测试账号与预约种子。无业务库权限 → 2。"""
    try:
        _assert_test_db()
    except SystemExit as exc:
        _emit("seed", "db_gate", False, exit_code=int(exc.code))
        return int(exc.code)

    from app.database import SessionLocal
    from app.models.user import User
    from app.utils.password import hash_password

    pwd = os.getenv("LAB_SMOKE_PASSWORD", "123456")
    created = []
    with SessionLocal() as db:
        for username, name in (("smoke_a", "冒烟甲"), ("smoke_b", "冒烟乙")):
            user = db.query(User).filter(User.username == username).first()
            if user is None:
                user = User(
                    username=username,
                    password=hash_password(pwd),
                    name=name,
                    role="student",
                    status=1,
                )
                db.add(user)
                db.commit()
                db.refresh(user)
                created.append(username)
        state = {
            "seed_ids": {"users": ["smoke_a", "smoke_b"]},
            "created_users": created,
            "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    _emit("seed", "users", True, created=created)
    # 完整预约种子依赖业务表与开放时段；缺化学实验室时记 SKIP 而不是假装建成功。
    _emit(
        "seed",
        "reservations",
        False,
        exit_code=2,
        skip_reason="完整预约种子需测试库化学实验室/开放时段；请用专用 seed 或手工准备",
    )
    return 2


def phase_ai(*, token_a: str | None, token_b: str | None, api_base: str) -> int:
    if not token_a or not token_b:
        _emit(
            "ai",
            "prereq",
            False,
            exit_code=2,
            skip_reason="需要 --token-a / --token-b 或 LAB_TOKEN_A / LAB_TOKEN_B",
        )
        return 2

    import httpx

    # 最小可达性：写通道开着才能跑真实场景；否则明确 SKIP。
    try:
        with httpx.Client(base_url=api_base, timeout=10.0) as client:
            r = client.get(
                "/api/ai/chat/smoke-probe/state",
                headers={"Authorization": f"Bearer {token_a}"},
            )
    except Exception as exc:
        _emit("ai", "api_reach", False, exit_code=2, skip_reason=str(exc)[:80])
        return 2

    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    code = body.get("code")
    reason = (body.get("data") or {}).get("reason_code")
    if code in (409, 503) or reason in {
        "WRITE_CHANNEL_NOT_READY",
        "AGENT_DISABLED",
        "CHECKPOINTER_UNAVAILABLE",
    }:
        _emit(
            "ai",
            "write_channel",
            False,
            exit_code=2,
            skip_reason=reason or f"code={code}",
        )
        return 2

    _emit(
        "ai",
        "live_scenarios",
        False,
        exit_code=2,
        skip_reason="真实 LLM 创建/批准/拒绝等场景需 MCP+模型+种子；本轮确定性层已由 pytest 覆盖",
    )
    return 2


def phase_restart(*, stage: str, token_a: str | None, api_base: str, state_file: Path) -> int:
    if not token_a:
        _emit(
            "restart",
            "prereq",
            False,
            exit_code=2,
            skip_reason="需要 --token-a",
        )
        return 2
    if stage == "pause":
        _emit(
            "restart",
            "pause",
            False,
            exit_code=2,
            skip_reason="需真实 LLM 触发 interrupt 后写 state_file；请在写通道就绪后补跑",
        )
        return 2
    if stage == "resume":
        if not state_file.exists():
            _emit(
                "restart",
                "resume",
                False,
                exit_code=2,
                skip_reason="缺少 state_file，请先 --stage pause",
            )
            return 2
        _emit(
            "restart",
            "resume",
            False,
            exit_code=2,
            skip_reason="需人工重启 API 后补跑；确定性重启由 test_l2_pending_writes 覆盖",
        )
        return 2
    # stage=all：打印两阶段命令
    print(
        "restart 需人工两阶段：\n"
        f"  python -m scripts.smoke_l2 --phase restart --stage pause --token-a <A>\n"
        f"  # 重启 API（同一 sqlite）\n"
        f"  python -m scripts.smoke_l2 --phase restart --stage resume --token-a <A>"
    )
    return 2


def main() -> None:
    parser = argparse.ArgumentParser(description="L2.7 smoke")
    parser.add_argument(
        "--phase",
        required=True,
        choices=("contract", "seed", "ai", "restart", "unknown", "all"),
    )
    parser.add_argument("--stage", default="all", choices=("pause", "resume", "all"))
    parser.add_argument("--token-a", default=os.getenv("LAB_TOKEN_A"))
    parser.add_argument("--token-b", default=os.getenv("LAB_TOKEN_B"))
    parser.add_argument("--admin-token", default=os.getenv("LAB_ADMIN_TOKEN"))
    parser.add_argument(
        "--api-base",
        default=os.getenv("LAB_API_BASE_URL", "http://127.0.0.1:8000"),
    )
    parser.add_argument(
        "--state-file",
        default=os.getenv("LAB_SMOKE_L2_STATE", str(DEFAULT_STATE)),
    )
    parser.add_argument("--live-unknown", action="store_true")
    parser.add_argument("--json", action="store_true", help="兼容占位；默认已 JSONL")
    args = parser.parse_args()
    state_file = Path(args.state_file)

    if args.phase == "contract":
        raise SystemExit(phase_contract())
    if args.phase == "unknown":
        raise SystemExit(phase_unknown(live=args.live_unknown))
    if args.phase == "seed":
        raise SystemExit(phase_seed(state_file))
    if args.phase == "ai":
        raise SystemExit(
            phase_ai(token_a=args.token_a, token_b=args.token_b, api_base=args.api_base)
        )
    if args.phase == "restart":
        raise SystemExit(
            phase_restart(
                stage=args.stage,
                token_a=args.token_a,
                api_base=args.api_base,
                state_file=state_file,
            )
        )
    # all
    codes = []
    codes.append(phase_contract())
    codes.append(phase_seed(state_file))
    codes.append(
        phase_ai(token_a=args.token_a, token_b=args.token_b, api_base=args.api_base)
    )
    codes.append(phase_unknown(live=args.live_unknown))
    print(
        "restart 不在 all 内。补跑：\n"
        "  python -m scripts.smoke_l2 --phase restart --stage pause --token-a <A>\n"
        "  python -m scripts.smoke_l2 --phase restart --stage resume --token-a <A>"
    )
    if any(c == 1 for c in codes):
        raise SystemExit(1)
    if any(c == 2 for c in codes):
        raise SystemExit(2)
    raise SystemExit(0)


if __name__ == "__main__":
    main()
