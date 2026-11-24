"""L2.4 直调验收入口。

默认只核对 clerk 装配（不连模型、不写库）。
真实「暂停 → approve 只写一次」需要本机 LLM、MCP 和数据库，用 --live。

    python -m scripts.check_l2_hitl
    python -m scripts.check_l2_hitl --live
"""

from __future__ import annotations

import argparse
import asyncio
import sys


def check_assembly() -> None:
    from harness_engineering.agent.subagents.loader import load_subagent_configs
    from harness_engineering.agent.tool_contract import CLERK_TOOLS, WRITE_TOOLS

    off = {c["name"] for c in load_subagent_configs(write_enabled=False)}
    on = {c["name"]: c for c in load_subagent_configs(write_enabled=True)}
    if off != {"lab-analyst", "personal-analyst"}:
        raise SystemExit(f"写关闭应只有两个只读子 Agent，实际 {sorted(off)}")
    clerk = on.get("reservation-clerk")
    if clerk is None:
        raise SystemExit("写打开缺少 reservation-clerk")
    if set(clerk["tools"]) != set(CLERK_TOOLS):
        raise SystemExit("clerk 工具集不是 12 个")
    if set(clerk["interrupt_on"]) != set(WRITE_TOOLS):
        raise SystemExit("interrupt_on 没有盖住 4 个写工具")
    for rule in clerk["interrupt_on"].values():
        if set(rule["allowed_decisions"]) != {"approve", "reject"}:
            raise SystemExit("clerk 只能启用 approve/reject")
    print("PASS assembly write_off=2 write_on=3 interrupt_on=4")


async def _live() -> None:
    raise SystemExit(
        "live 场景要在写开关、checkpointer、MCP 和模型都就绪后，"
        "按 L2.4 §12.4 直调 create_main_agent；本脚本不代跑真实写入。"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    check_assembly()
    if args.live:
        asyncio.run(_live())


if __name__ == "__main__":
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))
    main()
