"""L0.7 总冒烟编排：复用各层脚本，统一参数与退出码。

用法：
  python scripts/smoke_l0.py --phase up --token-a <A> --token-b <B> [--admin-token <admin>]
  python scripts/smoke_l0.py --phase down --token-a <A>
  python scripts/smoke_l0.py --phase ai --token-a <A> --token-b <B>
  python scripts/smoke_l0.py --phase all --token-a <A> --token-b <B> [--with-ai]

退出码：0 通过 / 1 断言失败 / 2 前置条件不足
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = BACKEND_ROOT / "scripts"

# MCP 停机时可能落在装配失败或上游不可用（禁止 AGENT_UNAVAILABLE）
_DOWN_CODES = frozenset(
    {
        "AGENT_TOOLS_UNAVAILABLE",
        "AGENT_NOT_READY",
        "UPSTREAM_UNAVAILABLE",
    }
)


def _fail(msg: str, code: int = 1) -> None:
    print(f"FAIL: {msg}")
    raise SystemExit(code)


def _ok(msg: str) -> None:
    print(f"OK: {msg}")


def _run_script(args: list[str], env: dict[str, str] | None = None) -> None:
    cmd = [sys.executable, *args]
    print("RUN:", " ".join(cmd))
    merged = os.environ.copy()
    if env:
        merged.update(env)
    merged.setdefault("NO_PROXY", "127.0.0.1,localhost")
    merged.setdefault("no_proxy", "127.0.0.1,localhost")
    proc = subprocess.run(cmd, cwd=str(BACKEND_ROOT), env=merged)
    if proc.returncode != 0:
        raise SystemExit(proc.returncode)


def _probe_api(api_base: str) -> None:
    try:
        with httpx.Client(base_url=api_base, timeout=5.0) as client:
            res = client.get("/")
            if res.status_code >= 500:
                _fail(f"API 不可用 HTTP {res.status_code}", code=2)
    except httpx.HTTPError as exc:
        _fail(f"API 不可达：{exc}", code=2)
    _ok(f"API 可达 {api_base}")


def _probe_mcp(mcp_url: str, *, expect_down: bool) -> None:
    try:
        with httpx.Client(timeout=3.0) as client:
            res = client.get(mcp_url.replace("/sse", "/"), follow_redirects=True)
            reachable = res.status_code < 500
    except httpx.HTTPError:
        reachable = False

    if expect_down and reachable:
        # SSE 端点 GET 可能 406/405，再试 TCP 风格：能连上就算可达
        try:
            with httpx.Client(timeout=2.0) as client:
                client.get(mcp_url, timeout=2.0)
            _fail("MCP 仍可达，请先停掉 MCP 进程再跑 --phase down", code=2)
        except httpx.HTTPError:
            _ok("MCP 探测为不可达")
            return
    if expect_down and not reachable:
        _ok("MCP 不可达（符合 down 前置）")
        return
    if not expect_down and not reachable:
        _fail(f"MCP 不可达：{mcp_url}", code=2)
    _ok(f"MCP 可达 {mcp_url}")


def _parse_sse(body: str) -> list[dict]:
    events = []
    for block in body.split("\n\n"):
        for line in block.split("\n"):
            if line.startswith("data:"):
                events.append(json.loads(line[5:].strip()))
    return events


def _phase_up(args: argparse.Namespace) -> None:
    api_base = args.api_base.rstrip("/")
    _probe_api(api_base)
    _probe_mcp(args.mcp_url, expect_down=False)

    env = {
        "LAB_TEST_TOKEN": args.token_a,
        "LAB_MCP_SSE_URL": args.mcp_url,
        "LAB_API_BASE_URL": api_base,
    }
    _run_script([str(SCRIPTS / "check_mcp_public.py")], env=env)

    iso = [
        str(SCRIPTS / "smoke_l0_isolation.py"),
        "--token-a",
        args.token_a,
        "--token-b",
        args.token_b,
        "--api-base",
        api_base,
        "--mcp-url",
        args.mcp_url,
    ]
    if args.admin_token:
        iso.extend(["--admin-token", args.admin_token])
    _run_script(iso)

    trace = [
        str(SCRIPTS / "smoke_l0_trace.py"),
        "--token",
        args.token_a,
        "--api-base",
        api_base,
        "--trace-dir",
        args.trace_dir,
    ]
    if args.admin_token:
        trace.extend(["--admin-token", args.admin_token])
    _run_script(trace)
    _ok("phase up ALL PASS")


def _phase_down(args: argparse.Namespace) -> None:
    api_base = args.api_base.rstrip("/")
    _probe_api(api_base)
    _probe_mcp(args.mcp_url, expect_down=True)

    with httpx.Client(base_url=api_base, timeout=60.0) as client:
        with client.stream(
            "POST",
            "/api/ai/chat/stream",
            headers={"Authorization": f"Bearer {args.token_a}"},
            json={"messages": [{"role": "user", "content": "现在有哪些实验室"}]},
        ) as res:
            ctype = res.headers.get("content-type", "")
            if "text/event-stream" not in ctype:
                _fail(f"期望 SSE，得到 {res.status_code} {res.read()[:200]!r}", code=2)
            body = "".join(res.iter_text())

    events = _parse_sse(body)
    types = [e.get("type") for e in events]
    if "done" in types:
        _fail(f"MCP 停机仍出现 done：{types}")
    errors = [e for e in events if e.get("type") == "error"]
    if not errors:
        _fail(f"MCP 停机未出现 error：{types}")
    code = errors[-1].get("error_code")
    if code not in _DOWN_CODES:
        _fail(f"error_code={code} 不在 {_DOWN_CODES}")
    if "message" in errors[-1] and errors[-1].get("message"):
        # 允许缺省；若带 message 也不当失败，但打印提示
        print(f"NOTE: 终止帧仍带 message（前端应优先用码表）: {errors[-1].get('message')}")
    _ok(f"phase down SSE error_code={code} 无 done")
    print("HINT: 重启 MCP；若 Agent 缓存失效，重启 API 或等 TTL 300s")
    _ok("phase down ALL PASS")


def _phase_ai(args: argparse.Namespace) -> None:
    api_base = args.api_base.rstrip("/")
    env = {
        "LAB_TEST_TOKEN": args.token_a,
        "LAB_API_BASE_URL": api_base,
        "LAB_MCP_SSE_URL": args.mcp_url,
    }
    _run_script([str(SCRIPTS / "check_agent_chat.py")], env=env)

    # A/B 私有问题：只断言 SSE 结构与终止形态，正文人工复核
    def _ask(token: str, text: str) -> list[dict]:
        with httpx.Client(base_url=api_base, timeout=120.0) as client:
            with client.stream(
                "POST",
                "/api/ai/chat/stream",
                headers={"Authorization": f"Bearer {token}"},
                json={"messages": [{"role": "user", "content": text}]},
            ) as res:
                if "text/event-stream" not in res.headers.get("content-type", ""):
                    _fail(f"非 SSE：{res.status_code}", code=2)
                body = "".join(res.iter_text())
        return _parse_sse(body)

    events_a = _ask(args.token_a, "我有哪些培训记录？")
    types_a = [e.get("type") for e in events_a]
    if "done" not in types_a and "error" not in types_a:
        _fail(f"A 私有问未正常结束：{types_a}")
    tool_names = [
        e.get("name")
        for e in events_a
        if e.get("type") in {"tool_start", "tool_end", "tool_result"}
    ]
    if tool_names and "training_list_mine" not in tool_names:
        print(f"NOTE: 工具名未直接看到 training_list_mine：{tool_names}")
    _ok(f"A 私有问事件链 types={types_a}")

    if args.token_b:
        events_b = _ask(args.token_b, "我有哪些培训记录？")
        types_b = [e.get("type") for e in events_b]
        if "done" not in types_b and "error" not in types_b:
            _fail(f"B 私有问未正常结束：{types_b}")
        _ok(f"B 私有问事件链 types={types_b}")
        print("NOTE: 请人工核对 A/B 正文设备名互不串")

    _ok("phase ai ALL PASS（正文需人工复核）")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="L0.7 smoke orchestrator")
    parser.add_argument(
        "--phase",
        choices=("up", "down", "ai", "all"),
        required=True,
    )
    parser.add_argument("--token-a", default=os.getenv("LAB_TOKEN_A", ""))
    parser.add_argument("--token-b", default=os.getenv("LAB_TOKEN_B", ""))
    parser.add_argument("--admin-token", default=os.getenv("LAB_ADMIN_TOKEN", ""))
    parser.add_argument("--api-base", default=os.getenv("LAB_API_BASE_URL", "http://127.0.0.1:8000"))
    parser.add_argument(
        "--mcp-url",
        default=os.getenv("LAB_MCP_SSE_URL", "http://127.0.0.1:9100/sse"),
    )
    parser.add_argument(
        "--trace-dir",
        default=str(BACKEND_ROOT / "data" / "agent" / "traces"),
    )
    parser.add_argument("--with-ai", action="store_true")
    args = parser.parse_args(argv)

    if args.phase in {"up", "all", "ai"} and not args.token_a:
        _fail("需要 --token-a 或 LAB_TOKEN_A", code=2)
    if args.phase in {"up", "all"} and not args.token_b:
        _fail("需要 --token-b 或 LAB_TOKEN_B", code=2)
    if args.phase == "down" and not args.token_a:
        _fail("需要 --token-a 或 LAB_TOKEN_A", code=2)
    if args.phase == "ai" and not args.token_b:
        print("NOTE: 未提供 token-b，只跑 A 侧 ai 检查")

    if args.phase == "up":
        _phase_up(args)
        if args.with_ai:
            _phase_ai(args)
    elif args.phase == "down":
        _phase_down(args)
    elif args.phase == "ai":
        _phase_ai(args)
    elif args.phase == "all":
        _phase_up(args)
        _phase_ai(args)

    print("ALL PASS")


if __name__ == "__main__":
    main()
