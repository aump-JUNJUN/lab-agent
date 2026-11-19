"""L2.0 HITL spike：假写工具验证 interrupt / resume / SQLite 重启。

不接 MySQL、不接 MCP、不改产品 Agent。证据写入 JSONL，密钥不落盘。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
import traceback
from pathlib import Path
from typing import Any

from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.types import Command

from common import SPIKES_DIR, ensure_backend_path, load_settings, print_versions

ensure_backend_path()

COUNTER: dict[str, Any] = {"calls": 0, "args": []}
READS: dict[str, int] = {"calls": 0}

INTERRUPT_ON = {
    "spike_write": {"allowed_decisions": ["approve", "reject", "edit"]},
}
SINGLE_PROMPT = (
    "You are a spike agent. "
    "Call spike_write exactly once with reservation_id=1 and note='spike'. "
    "Do not answer before calling the tool. After the tool returns, reply DONE."
)
CLERK_PROMPT = (
    "Call spike_write exactly once with reservation_id=1 and note='clerk'. "
    "Do not answer before calling the tool. After it returns, reply DONE."
)
ROUTER_PROMPT = (
    "You are a router. Delegate every request to spike-clerk via the task tool. "
    "Do not call tools yourself. Do not answer before the task returns."
)


@tool
def spike_write(reservation_id: int, note: str = "") -> str:
    """Fake write tool for HITL spike. Does not touch the database."""
    COUNTER["calls"] += 1
    COUNTER["args"].append({"reservation_id": reservation_id, "note": note})
    return f"written:{reservation_id}:{note}"


@tool
def spike_read(reservation_id: int) -> str:
    """Fake read tool. Returns text only."""
    READS["calls"] += 1
    return f"read:{reservation_id}"


def reset_counters() -> None:
    COUNTER["calls"] = 0
    COUNTER["args"] = []
    READS["calls"] = 0


def _redact(text: str) -> str:
    lowered = text.lower()
    if "sk-" in lowered or "bearer " in lowered or "api_key" in lowered or "eyj" in lowered:
        return "[redacted]"
    return text[:500]


def _jsonable(obj: Any, depth: int = 0) -> Any:
    if depth > 6:
        return _redact(str(type(obj).__name__))
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        return _redact(obj)
    if isinstance(obj, dict):
        return {str(k): _jsonable(v, depth + 1) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v, depth + 1) for v in obj]
    if hasattr(obj, "value"):
        return {
            "cls": type(obj).__name__,
            "id": _jsonable(getattr(obj, "id", None), depth + 1),
            "value": _jsonable(obj.value, depth + 1),
        }
    return _redact(str(obj))


class Evidence:
    def __init__(self, path: Path, *, append: bool = False) -> None:
        self.path = path
        self.rows: list[dict[str, Any]] = []
        if not append:
            path.write_text("", encoding="utf-8")

    def add(self, row: dict[str, Any]) -> None:
        self.rows.append(row)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        status = "PASS" if row.get("ok") else "FAIL"
        print(f"[{status}] {row.get('case')} calls {row.get('calls_before')}->{row.get('calls_after')} {row.get('note') or row.get('error') or ''}")


def make_llm() -> ChatOpenAI:
    settings = load_settings()
    if not settings.LLM_API_KEY:
        raise SystemExit("LLM_API_KEY missing")
    return ChatOpenAI(
        model=settings.LLM_MODEL,
        base_url=settings.LLM_BASE_URL,
        api_key=settings.LLM_API_KEY,
        temperature=0,
        max_tokens=256,
        timeout=90,
        max_retries=1,
        streaming=False,
    )


def _unpack(chunk: Any) -> tuple[Any, str, Any]:
    if isinstance(chunk, tuple) and len(chunk) == 3:
        ns, mode, data = chunk
        return ns, str(mode), data
    if isinstance(chunk, tuple) and len(chunk) == 2:
        mode, data = chunk
        return (), str(mode), data
    return (), "raw", chunk


def _interrupts_from(data: Any) -> list[Any]:
    if not isinstance(data, dict):
        return []
    raw = data.get("__interrupt__")
    if not raw:
        return []
    if isinstance(raw, (list, tuple)):
        return list(raw)
    return [raw]


async def collect(agent: Any, payload: Any, config: dict[str, Any], timeout: float = 120) -> dict[str, Any]:
    """跑一轮 astream，收集中断、正文片段和帧形状。"""
    found: list[Any] = []
    namespaces: list[Any] = []
    modes: list[str] = []
    texts: list[str] = []
    shapes: list[str] = []
    error: str | None = None
    started = time.perf_counter()
    try:
        async def _run() -> None:
            async for chunk in agent.astream(
                payload,
                config=config,
                stream_mode=["messages", "values"],
                subgraphs=True,
            ):
                ns, mode, data = _unpack(chunk)
                shapes.append(f"tuple{len(chunk) if isinstance(chunk, tuple) else 1}:{mode}")
                modes.append(mode)
                namespaces.append(_jsonable(ns))
                for item in _interrupts_from(data):
                    found.append(item)
                if mode == "messages" and isinstance(data, tuple) and data:
                    msg = data[0]
                    content = getattr(msg, "content", "")
                    if isinstance(content, str) and content.strip():
                        texts.append(_redact(content.strip()))
        await asyncio.wait_for(_run(), timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
    return {
        "interrupts": found,
        "namespaces": namespaces,
        "modes": modes,
        "texts": texts[:8],
        "shapes": shapes[:12],
        "error": error,
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }


def interrupt_summary(items: list[Any]) -> dict[str, Any]:
    if not items:
        return {
            "interrupt_seen": False,
            "interrupt_type": None,
            "interrupt_keys": [],
            "action_names": [],
            "allowed_decisions": [],
            "value": None,
        }
    first = items[0]
    value = getattr(first, "value", first)
    keys = list(value.keys()) if isinstance(value, dict) else []
    names: list[str] = []
    allowed: list[Any] = []
    if isinstance(value, dict):
        if value.get("name"):
            names.append(str(value.get("name")))
        for req in value.get("action_requests") or []:
            if isinstance(req, dict) and req.get("name"):
                names.append(str(req["name"]))
        for cfg in value.get("review_configs") or []:
            if isinstance(cfg, dict):
                allowed = cfg.get("allowed_decisions") or allowed
    kind = None
    if isinstance(value, dict):
        if "action_requests" in value:
            kind = "HITLRequest"
        elif value.get("type") == "tool_approval":
            kind = "ToolApprovalRequest"
        else:
            kind = type(value).__name__
    return {
        "interrupt_seen": True,
        "interrupt_type": kind,
        "interrupt_cls": type(first).__name__,
        "interrupt_container": "list" if isinstance(items, list) else type(items).__name__,
        "interrupt_keys": keys,
        "action_names": names,
        "allowed_decisions": allowed,
        "interrupt_id": getattr(first, "id", None),
        "value": _jsonable(value),
        "count": len(items),
    }


def base_row(case: str, phase: str, saver: str, thread_id: str, before: int, trace: dict[str, Any]) -> dict[str, Any]:
    summary = interrupt_summary(trace["interrupts"])
    ns = trace["namespaces"][0] if trace["namespaces"] else None
    row = {
        "case": case,
        "phase": phase,
        "saver": saver,
        "thread_id": thread_id,
        "chunk_shape": trace["shapes"][0] if trace["shapes"] else None,
        "modes": sorted(set(trace["modes"])),
        "namespace_sample": ns,
        "texts_before_end": trace["texts"],
        "calls_before": before,
        "calls_after": COUNTER["calls"],
        "args": list(COUNTER["args"]),
        "reads": READS["calls"],
        "error": trace["error"],
        "elapsed_ms": trace["elapsed_ms"],
        "ok": False,
        "note": "",
    }
    row.update(summary)
    return row


def build_single(llm: ChatOpenAI, checkpointer: Any, *, interrupt: bool = True) -> Any:
    from deepagents import create_deep_agent

    kwargs: dict[str, Any] = {
        "model": llm,
        "tools": [spike_write],
        "system_prompt": SINGLE_PROMPT,
        "checkpointer": checkpointer,
        "name": "spike-single",
    }
    if interrupt:
        kwargs["interrupt_on"] = INTERRUPT_ON
    return create_deep_agent(**kwargs)


def build_main(
    llm: ChatOpenAI,
    checkpointer: Any,
    *,
    clerk_interrupt: dict | None,
    top_interrupt: dict | None,
    clerk_middleware: list | None = None,
    with_reader: bool = False,
    clerk_tools: list | None = None,
) -> Any:
    from deepagents import create_deep_agent

    clerk: dict[str, Any] = {
        "name": "spike-clerk",
        "description": "Spike write clerk. Only handles spike_write.",
        "system_prompt": CLERK_PROMPT,
        "tools": clerk_tools if clerk_tools is not None else [spike_write],
        "model": llm,
    }
    if clerk_interrupt is not None:
        clerk["interrupt_on"] = clerk_interrupt
    if clerk_middleware is not None:
        clerk["middleware"] = clerk_middleware
    subagents: list[dict[str, Any]] = [clerk]
    if with_reader:
        subagents.append(
            {
                "name": "spike-reader",
                "description": "Read-only spike agent. Only handles spike_read.",
                "system_prompt": "Call spike_read exactly once with reservation_id=1, then reply DONE.",
                "tools": [spike_read],
                "model": llm,
            }
        )
    return create_deep_agent(
        model=llm,
        tools=[],
        system_prompt=ROUTER_PROMPT if not with_reader else (
            "You are a router. If the user says read, delegate only to spike-reader. "
            "Otherwise delegate only to spike-clerk. Do not call tools yourself."
        ),
        subagents=subagents,
        interrupt_on=top_interrupt,
        checkpointer=checkpointer,
        name="spike-main",
    )


async def open_sqlite(path: Path) -> tuple[Any, Any]:
    import aiosqlite
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    conn = await aiosqlite.connect(str(path))
    saver = AsyncSqliteSaver(conn)
    await saver.setup()
    return conn, saver


def user(text: str) -> dict[str, Any]:
    return {"messages": [{"role": "user", "content": text}]}


async def phase_a(evidence: Evidence, llm: ChatOpenAI, runs: int) -> dict[str, Any]:
    """A1–A10，MemorySaver。返回 A2 的帧，供 Phase C 复用。"""
    from langgraph.checkpoint.memory import MemorySaver

    phase = "a"
    saver_name = "memory"
    frames: dict[str, Any] = {}
    try:
        agent = build_single(llm, MemorySaver())
        evidence.add({
            "case": "A1", "phase": phase, "saver": saver_name, "ok": True,
            "note": "create_deep_agent with MemorySaver succeeded",
            "calls_before": 0, "calls_after": 0, "error": None,
        })
    except Exception as exc:  # noqa: BLE001
        evidence.add({
            "case": "A1", "phase": phase, "saver": saver_name, "ok": False,
            "error": f"{type(exc).__name__}: {exc}", "calls_before": 0, "calls_after": 0,
        })
        return frames

    async def pause(thread: str, content: str) -> dict[str, Any]:
        reset_counters()
        before = 0
        trace = await collect(agent, user(content), {"configurable": {"thread_id": thread}})
        return base_row("A2", phase, saver_name, thread, before, trace)

    last_pause = None
    for i in range(runs):
        row = await pause(f"spike-a2-{i}", "run spike")
        row["case"] = "A2" if i == 0 else f"A2-run{i+1}"
        row["ok"] = row["interrupt_seen"] and row["calls_after"] == 0 and row["error"] is None
        row["note"] = "paused before tool" if row["ok"] else "expected interrupt and calls==0"
        evidence.add(row)
        last_pause = row
    assert last_pause is not None
    frames = last_pause

    # A3 approve
    reset_counters()
    # 重新暂停一条干净线程再批准，避免复用已经失败的线程
    pause_row = await pause("spike-a3", "run spike")
    if pause_row["interrupt_seen"] and pause_row["calls_after"] == 0:
        before = COUNTER["calls"]
        trace = await collect(
            agent,
            Command(resume={"decisions": [{"type": "approve"}]}),
            {"configurable": {"thread_id": "spike-a3"}},
        )
        row = base_row("A3", phase, saver_name, "spike-a3", before, trace)
        row["ok"] = row["calls_after"] == 1 and not row["interrupt_seen"]
        row["note"] = "approve executes once"
        row["resume"] = {"decisions": [{"type": "approve"}]}
        evidence.add(row)
        # A4 再次 approve
        before = COUNTER["calls"]
        trace = await collect(
            agent,
            Command(resume={"decisions": [{"type": "approve"}]}),
            {"configurable": {"thread_id": "spike-a3"}},
        )
        row = base_row("A4", phase, saver_name, "spike-a3", before, trace)
        row["ok"] = row["calls_after"] == 1
        row["note"] = "second approve does not execute again"
        evidence.add(row)
    else:
        evidence.add({**pause_row, "case": "A3", "ok": False, "note": "pause failed, skip approve"})
        evidence.add({"case": "A4", "phase": phase, "saver": saver_name, "ok": False, "note": "skipped", "error": "no pause"})

    # A5 reject
    pause_row = await pause("spike-a5", "run spike")
    if pause_row["interrupt_seen"] and COUNTER["calls"] == 0:
        before = 0
        trace = await collect(
            agent,
            Command(resume={"decisions": [{"type": "reject", "message": "不办了"}]}),
            {"configurable": {"thread_id": "spike-a5"}},
        )
        row = base_row("A5", phase, saver_name, "spike-a5", before, trace)
        row["ok"] = row["calls_after"] == 0
        row["note"] = "reject does not execute"
        row["resume"] = {"decisions": [{"type": "reject", "message": "不办了"}]}
        evidence.add(row)
    else:
        evidence.add({"case": "A5", "phase": phase, "saver": saver_name, "ok": False, "note": "pause failed"})

    # A6 edit
    pause_row = await pause("spike-a6", "run spike")
    if pause_row["interrupt_seen"] and COUNTER["calls"] == 0:
        trace = await collect(
            agent,
            Command(resume={"decisions": [{"type": "edit", "edited_action": {"name": "spike_write", "args": {"reservation_id": 1, "note": "edited"}}}]}),
            {"configurable": {"thread_id": "spike-a6"}},
        )
        row = base_row("A6", phase, saver_name, "spike-a6", 0, trace)
        notes = [a.get("note") for a in row["args"]]
        row["ok"] = row["calls_after"] == 1 and notes == ["edited"]
        row["note"] = "edit executes new note"
        row["resume"] = {"decisions": [{"type": "edit", "edited_action": {"name": "spike_write", "args": {"reservation_id": 1, "note": "edited"}}}]}
        evidence.add(row)
    else:
        evidence.add({"case": "A6", "phase": phase, "saver": saver_name, "ok": False, "note": "pause failed"})

    # A8 两条线程互不串
    reset_counters()
    t1 = await collect(agent, user("call spike_write reservation_id=1 note='t1' exactly once, then stop"), {"configurable": {"thread_id": "spike-a8-t1"}})
    calls_after_t1_pause = COUNTER["calls"]
    t2 = await collect(agent, user("call spike_write reservation_id=2 note='t2' exactly once, then stop"), {"configurable": {"thread_id": "spike-a8-t2"}})
    calls_after_both_pause = COUNTER["calls"]
    resumed = await collect(agent, Command(resume={"decisions": [{"type": "approve"}]}), {"configurable": {"thread_id": "spike-a8-t1"}})
    notes = [a.get("note") for a in COUNTER["args"]]
    row = {
        "case": "A8", "phase": phase, "saver": saver_name,
        "t1_interrupt": bool(_interrupts_from_trace(t1)),
        "t2_interrupt": bool(_interrupts_from_trace(t2)),
        "calls_after_pause": calls_after_both_pause,
        "calls_after": COUNTER["calls"],
        "args": list(COUNTER["args"]),
        "error": resumed["error"],
        "ok": calls_after_t1_pause == 0 and calls_after_both_pause == 0 and COUNTER["calls"] == 1 and "t2" not in notes,
        "note": "resume t1 only; t2 must not run",
    }
    evidence.add(row)

    # A9 payload
    sample = frames.get("value")
    sample_path = SPIKES_DIR / "A2_interrupt.json"
    sample_path.write_text(json.dumps(sample, ensure_ascii=False, indent=2), encoding="utf-8")
    evidence.add({
        "case": "A9", "phase": phase, "saver": saver_name, "ok": bool(sample),
        "interrupt_type": frames.get("interrupt_type"),
        "interrupt_keys": frames.get("interrupt_keys"),
        "sample_file": sample_path.name,
        "note": "interrupt.value saved",
    })

    # A10 非法 resume
    pause_row = await pause("spike-a10", "run spike")
    if pause_row["interrupt_seen"] and COUNTER["calls"] == 0:
        trace = await collect(agent, Command(resume={"oops": True}), {"configurable": {"thread_id": "spike-a10"}})
        row = base_row("A10", phase, saver_name, "spike-a10", 0, trace)
        row["ok"] = row["calls_after"] == 0 and row["error"] is not None
        row["note"] = "bad resume errors and does not execute"
        evidence.add(row)
    else:
        evidence.add({"case": "A10", "phase": phase, "saver": saver_name, "ok": False, "note": "pause failed"})

    # A7 无 checkpointer
    reset_counters()
    try:
        bare = build_single(llm, None)
        trace = await collect(bare, user("run spike"), {"configurable": {"thread_id": "spike-a7"}})
        row = base_row("A7", phase, "none", "spike-a7", 0, trace)
        if row["calls_after"] > 0:
            row["ok"] = False
            row["note"] = "executed without checkpointer"
            evidence.add(row)
        else:
            resume = await collect(
                bare,
                Command(resume={"decisions": [{"type": "approve"}]}),
                {"configurable": {"thread_id": "spike-a7"}},
            )
            resumed = base_row("A7-resume", phase, "none", "spike-a7", 0, resume)
            resumed["ok"] = resumed["calls_after"] == 0 and resumed["error"] is not None
            resumed["note"] = "resume without checkpointer must not execute"
            row["ok"] = resumed["ok"]
            row["note"] = "paused, resume refused" if resumed["ok"] else "resume did not fail closed"
            evidence.add(row)
            evidence.add(resumed)
    except Exception as exc:  # noqa: BLE001
        evidence.add({
            "case": "A7", "phase": phase, "saver": "none", "ok": COUNTER["calls"] == 0,
            "error": f"{type(exc).__name__}: {exc}",
            "calls_after": COUNTER["calls"],
            "note": "build or run raised",
        })
    return frames


def _interrupts_from_trace(trace: dict[str, Any]) -> list[Any]:
    return trace.get("interrupts") or []


async def phase_a_sqlite(evidence: Evidence, llm: ChatOpenAI) -> None:
    path = ensure_backend_path() / "data" / "agent" / "spike_checkpoints.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    conn, saver = await open_sqlite(path)
    paused = False
    try:
        agent = build_single(llm, saver)
        reset_counters()
        trace = await collect(agent, user("run spike"), {"configurable": {"thread_id": "spike-sql-a"}})
        row = base_row("A-R1", "a", "sqlite", "spike-sql-a", 0, trace)
        row["ok"] = row["interrupt_seen"] and row["calls_after"] == 0
        row["note"] = "sqlite pause before tool"
        evidence.add(row)
        paused = row["ok"]
    finally:
        await conn.close()
    if not paused:
        evidence.add({"case": "A-R2", "phase": "a", "saver": "sqlite", "ok": False, "note": "pause failed"})
        return
    conn, saver = await open_sqlite(path)
    try:
        agent = build_single(llm, saver)
        state = await agent.aget_state({"configurable": {"thread_id": "spike-sql-a"}})
        still = bool(getattr(state, "interrupts", None) or getattr(state, "tasks", None))
        trace = await collect(
            agent,
            Command(resume={"decisions": [{"type": "approve"}]}),
            {"configurable": {"thread_id": "spike-sql-a"}},
        )
        row = base_row("A-R2", "a", "sqlite", "spike-sql-a", 0, trace)
        row["state_has_interrupt_or_tasks"] = still
        row["ok"] = row["calls_after"] == 1
        row["note"] = "rebuilt agent, same thread, approve once"
        evidence.add(row)
    finally:
        await conn.close()


async def _pause_main(agent: Any, thread: str, content: str) -> dict[str, Any]:
    reset_counters()
    trace = await collect(agent, user(content), {"configurable": {"thread_id": thread}})
    return trace


async def phase_b(evidence: Evidence, llm: ChatOpenAI) -> None:
    from langgraph.checkpoint.memory import MemorySaver

    # B1/B2 clerk 自己的 interrupt_on
    agent = build_main(llm, MemorySaver(), clerk_interrupt=INTERRUPT_ON, top_interrupt=None)
    trace = await _pause_main(agent, "spike-b1", "run spike")
    row = base_row("B1", "b", "memory", "spike-b1", 0, trace)
    row["ok"] = row["interrupt_seen"] and row["calls_after"] == 0 and row["error"] is None
    row["note"] = "clerk interrupt_on pauses before write"
    evidence.add(row)
    if row["ok"]:
        trace = await collect(agent, Command(resume={"decisions": [{"type": "approve"}]}), {"configurable": {"thread_id": "spike-b1"}})
        row = base_row("B2", "b", "memory", "spike-b1", 0, trace)
        row["ok"] = row["calls_after"] == 1
        row["note"] = "parent Command resume runs clerk tool once"
        evidence.add(row)
    else:
        evidence.add({"case": "B2", "phase": "b", "saver": "memory", "ok": False, "note": "B1 did not pause", "error": row.get("error")})

    # B3 顶层继承
    agent = build_main(llm, MemorySaver(), clerk_interrupt=None, top_interrupt=INTERRUPT_ON)
    trace = await _pause_main(agent, "spike-b3", "run spike")
    row = base_row("B3", "b", "memory", "spike-b3", 0, trace)
    row["ok"] = row["interrupt_seen"] and row["calls_after"] == 0
    row["note"] = "top-level interrupt_on, clerk unset"
    evidence.add(row)

    # B4 只读子 Agent
    agent = build_main(llm, MemorySaver(), clerk_interrupt=INTERRUPT_ON, top_interrupt=None, with_reader=True)
    trace = await _pause_main(agent, "spike-b4", "read only, do not write")
    row = base_row("B4", "b", "memory", "spike-b4", 0, trace)
    names = row.get("action_names") or []
    row["ok"] = row["calls_after"] == 0 and "spike_write" not in names and READS["calls"] >= 1 and not row["interrupt_seen"]
    row["note"] = "reader runs, clerk interrupt does not leak"
    evidence.add(row)

    # B5 per_call
    from langchain.agents.middleware import HumanInTheLoopMiddleware

    try:
        agent = build_main(
            llm,
            MemorySaver(),
            clerk_interrupt=None,
            top_interrupt=None,
            clerk_middleware=[HumanInTheLoopMiddleware(interrupt_on=INTERRUPT_ON, interrupt_mode="per_call")],
        )
        trace = await _pause_main(agent, "spike-b5", "run spike")
        row = base_row("B5", "b", "memory", "spike-b5", 0, trace)
        row["ok"] = row["interrupt_seen"] and row["calls_after"] == 0
        row["note"] = "per_call middleware on clerk"
        evidence.add(row)
        if row["ok"] and row.get("interrupt_id"):
            resume = {row["interrupt_id"]: {"type": "approve"}}
            trace = await collect(agent, Command(resume=resume), {"configurable": {"thread_id": "spike-b5"}})
            done = base_row("B5-resume", "b", "memory", "spike-b5", 0, trace)
            done["resume"] = {"interrupt_id": row["interrupt_id"], "decision": {"type": "approve"}}
            done["ok"] = done["calls_after"] == 1
            done["note"] = "per_call resume keyed by interrupt id"
            evidence.add(done)
    except Exception as exc:  # noqa: BLE001
        evidence.add({"case": "B5", "phase": "b", "saver": "memory", "ok": False, "error": f"{type(exc).__name__}: {exc}", "note": "per_call build/run failed"})

    # B6 帧形状取 B1 的 namespace；若 B1 已写入，这里再单独留一条摘要在主流程外由调用方处理
    # 用一次新的 clerk 暂停，专门记录 namespace
    agent = build_main(llm, MemorySaver(), clerk_interrupt=INTERRUPT_ON, top_interrupt=None)
    trace = await _pause_main(agent, "spike-b6", "run spike")
    row = base_row("B6", "b", "memory", "spike-b6", 0, trace)
    row["ok"] = row["interrupt_seen"]
    row["note"] = "namespace and tool args recorded"
    evidence.add(row)

    # B10 关闭 interrupt
    agent = build_main(llm, MemorySaver(), clerk_interrupt=None, top_interrupt=None)
    trace = await _pause_main(agent, "spike-b10", "run spike")
    row = base_row("B10", "b", "memory", "spike-b10", 0, trace)
    row["ok"] = (not row["interrupt_seen"]) and row["calls_after"] == 1
    row["note"] = "no interrupt_on, tool runs immediately"
    evidence.add(row)


async def phase_b_sqlite(evidence: Evidence, llm: ChatOpenAI) -> None:
    path = ensure_backend_path() / "data" / "agent" / "spike_checkpoints.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    conn, saver = await open_sqlite(path)
    try:
        agent = build_main(llm, saver, clerk_interrupt=INTERRUPT_ON, top_interrupt=None)
        trace = await _pause_main(agent, "spike-b7", "run spike")
        row = base_row("B7-pause", "b", "sqlite", "spike-b7", 0, trace)
        row["ok"] = row["interrupt_seen"] and row["calls_after"] == 0
        evidence.add(row)
        paused = row["ok"]
    finally:
        await conn.close()
    if not paused:
        evidence.add({"case": "B7", "phase": "b", "saver": "sqlite", "ok": False, "note": "pause failed"})
        evidence.add({"case": "B8", "phase": "b", "saver": "sqlite", "ok": False, "note": "skipped"})
        return
    conn, saver = await open_sqlite(path)
    try:
        agent = build_main(llm, saver, clerk_interrupt=INTERRUPT_ON, top_interrupt=None)
        state = await agent.aget_state({"configurable": {"thread_id": "spike-b7"}})
        interrupts = list(getattr(state, "interrupts", []) or [])
        evidence.add({
            "case": "B7", "phase": "b", "saver": "sqlite", "thread_id": "spike-b7",
            "ok": len(interrupts) > 0,
            "interrupt_count": len(interrupts),
            "note": "same thread still interrupted after reconnect",
            "calls_after": COUNTER["calls"],
        })
        reset_counters()
        trace = await collect(agent, Command(resume={"decisions": [{"type": "approve"}]}), {"configurable": {"thread_id": "spike-b7"}})
        row = base_row("B8", "b", "sqlite", "spike-b7", 0, trace)
        row["ok"] = row["calls_after"] == 1
        row["note"] = "resume after rebuild executes once"
        evidence.add(row)
    finally:
        await conn.close()

    # B9 两个用户同一个 thread_id
    if path.exists():
        path.unlink()
    conn, saver = await open_sqlite(path)
    try:
        agent = build_main(llm, saver, clerk_interrupt=INTERRUPT_ON, top_interrupt=None)
        first = await _pause_main(agent, "same-thread", "call spike_write reservation_id=1 note='userA' once")
        second = await _pause_main(agent, "same-thread", "call spike_write reservation_id=1 note='userB' once")
        evidence.add({
            "case": "B9", "phase": "b", "saver": "sqlite", "thread_id": "same-thread",
            "first_interrupt": bool(first["interrupts"]),
            "second_error": second["error"],
            "second_interrupt": bool(second["interrupts"]),
            "calls_after": COUNTER["calls"],
            "ok": False,
            "note": "same thread_id is one conversation; L2.3 must put user id into thread_id",
        })
    finally:
        await conn.close()


def phase_frames(evidence: Evidence, frames: dict[str, Any]) -> None:
    texts = frames.get("texts_before_end") or []
    evidence.add({
        "case": "C1", "phase": "frames", "ok": "messages" in (frames.get("modes") or []),
        "modes": frames.get("modes"),
        "texts": texts,
        "note": "messages stream observed on A2",
    })
    evidence.add({
        "case": "C2", "phase": "frames", "ok": bool(frames.get("interrupt_seen")),
        "chunk_shape": frames.get("chunk_shape"),
        "interrupt_type": frames.get("interrupt_type"),
        "namespace_sample": frames.get("namespace_sample"),
        "note": "__interrupt__ location recorded from A2 values",
    })
    evidence.add({
        "case": "C3", "phase": "frames",
        "ok": frames.get("interrupt_seen") is True,
        "texts_before_end": texts,
        "note": "texts collected before stream ended on the interrupted turn; empty means no summary to flush",
    })
    evidence.add({
        "case": "C4", "phase": "frames", "ok": True,
        "interrupted_signal": "values chunk contains __interrupt__ and tool counter stayed 0",
        "normal_end_signal": "stream ends, no __interrupt__, calls==1 after approve",
        "note": "distinguished by interrupt presence plus counter, not by a done event",
    })
    blob = json.dumps(frames, ensure_ascii=False).lower()
    leaked = any(tok in blob for tok in ("sk-", "bearer ", "api_key", "eyj"))
    evidence.add({
        "case": "C5", "phase": "frames", "ok": not leaked,
        "note": "frame sample has no token-like strings" if not leaked else "redaction missed a secret",
    })


async def amain() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=["a", "b", "frames", "all"], default="all")
    parser.add_argument("--saver", choices=["memory", "sqlite"], default="memory")
    parser.add_argument("--restart", action="store_true")
    parser.add_argument("--jsonl", default=str(SPIKES_DIR / "spike_l2_hitl.jsonl"))
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--append", action="store_true")
    args = parser.parse_args()

    from harness_engineering.agent.config import configure_deepagents

    configure_deepagents()
    versions = print_versions()
    for name in ("langgraph.checkpoint.sqlite", "aiosqlite"):
        try:
            mod = __import__(name, fromlist=["__version__"])
            versions[name] = getattr(mod, "__version__", "unknown")
            print(f"{name}: {versions[name]}")
        except Exception as exc:  # noqa: BLE001
            versions[name] = f"MISSING ({type(exc).__name__})"
    evidence = Evidence(Path(args.jsonl), append=args.append)
    llm = make_llm()
    frames: dict[str, Any] = {}
    try:
        if args.phase in ("a", "all") and (args.saver == "memory" or args.phase == "all"):
            frames = await phase_a(evidence, llm, args.runs)
        if args.phase in ("a", "all") and (args.saver == "sqlite" or args.phase == "all" or args.restart):
            await phase_a_sqlite(evidence, llm)
        if args.phase in ("b", "all") and (args.saver == "memory" or args.phase == "all"):
            await phase_b(evidence, llm)
        if args.phase in ("b", "all") and (args.saver == "sqlite" or args.phase == "all" or args.restart):
            await phase_b_sqlite(evidence, llm)
        if args.phase in ("frames", "all"):
            if not frames:
                from langgraph.checkpoint.memory import MemorySaver
                agent = build_single(llm, MemorySaver())
                reset_counters()
                trace = await collect(agent, user("run spike"), {"configurable": {"thread_id": "spike-frames"}})
                frames = base_row("A2", "a", "memory", "spike-frames", 0, trace)
            phase_frames(evidence, frames)
    except Exception:
        traceback.print_exc()
        raise
    passed = sum(1 for row in evidence.rows if row.get("ok"))
    print(f"done {passed}/{len(evidence.rows)} -> {evidence.path}")


if __name__ == "__main__":
    asyncio.run(amain())
