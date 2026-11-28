"""一轮对话的 JSONL trace：只收集与落盘，不决定 SSE 结果。

调用链（见 app/api/ai.py → stream_adapter.stream_agent_reply）：
  get_trace_writer()     → 进程内一个 TraceWriter（往哪写、开没开）
  TurnTrace(...)         → 这一轮的收集器，活在内存里
  tool_start/tool_end/mark_token → 适配器边翻译事件边往收集器上记
  finish                 → 定 outcome，只认第一次
  flush → writer.write   → 追加当天 JSONL 恰好一行

L0.6 本地黑匣子：一次成功进入 Agent 的请求，追加恰好一行。
不接 LangSmith / MySQL；写失败只告警，不打断主链路。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.config import BASE_DIR, UPLOAD_DIR
from app.schemas.ai import ChatMessage
from harness_engineering.agent.schema import LabContext

logger = logging.getLogger("lab_agent.api_view.trace")

# 文件名和 ts 用东八区，避免服务器 UTC 把「今天」切到昨天。
CST = timezone(timedelta(hours=8))
# 落盘只留预览：参数、结果、用户问题、错误文案各自封顶，避免把整段工具 JSON / 模型全文写进去。
PREVIEW_RESULT = 500
PREVIEW_ARGS = 300
PREVIEW_INPUT = 500
PREVIEW_ERROR = 200
# ai.py 的 finally 用这个超时包住 flush；写盘卡住不能拖住已经结束的 SSE。
TRACE_FLUSH_TIMEOUT = float(os.getenv("LAB_AGENT_TRACE_FLUSH_TIMEOUT", "1.0"))

# 两层打码：字典的键名命中敏感词就把值换成 ***；整段文本里再扫 Bearer 和 JWT 形态。
_SENSITIVE_KEY = re.compile(
    r"(token|authorization|password|secret|cookie|api_key)", re.I
)
_BEARER = re.compile(r"Bearer\s+[A-Za-z0-9._\-]+", re.I)
_JWT = re.compile(r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+")

# 进程内唯一的落盘器。None 表示还没初始化，由 get_trace_writer() 懒加载。
_writer: TraceWriter | None = None


def _env_bool(name: str, default: bool) -> bool:
    """读开关。环境变量没设时用 default（trace 默认开）。"""
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def safe_preview(value: Any, limit: int) -> str:
    """把任意值收成短文本，并打码凭证类字段/片段。

    工具参数、工具结果、最后一条用户问题、错误文案都走这里。
    字典先按键名打码再序列化，字符串直接扫 Bearer / JWT。
    超长截断并加省略号，空白压成一行，方便 JSONL 按行读。
    """

    def _clean(obj: Any) -> Any:
        # 只改键名命中敏感词的值，嵌套 dict/list 继续往下走。
        if isinstance(obj, dict):
            return {
                k: ("***" if _SENSITIVE_KEY.search(str(k)) else _clean(v))
                for k, v in obj.items()
            }
        if isinstance(obj, list):
            return [_clean(item) for item in obj]
        return obj

    if isinstance(value, dict) or isinstance(value, list):
        text = json.dumps(_clean(value), ensure_ascii=False, default=str)
    elif isinstance(value, str):
        text = value
    else:
        text = json.dumps(value, ensure_ascii=False, default=str)
    text = _BEARER.sub("Bearer ***", text)
    text = _JWT.sub("***", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        return text[:limit] + "…"
    return text


@dataclass
class _ToolCall:
    """一轮里的一次工具调用。status 从 running 走到 done / error，未结束被 finish 收成 aborted。"""

    name: str
    args: str
    started_at: float
    status: str = "running"
    latency_ms: int | None = None
    result_preview: str | None = None
    error_code: str | None = None
    run_id: str = ""


class TurnTrace:
    """
    一轮请求的收集器。finish 只认第一次；flush 幂等。
    这一轮进入 Agent 的请求，从开始记到落盘结束。
    ai.py 在学生且开关打开后创建一个。适配器只往上面记事件，不在这里决定推什么 SSE。

    适配器读图流时调用 tool_start / tool_end / mark_token，只往这份收集器上记账。
    """

    def __init__(
        self,
        *,
        ctx: LabContext,
        messages: list[ChatMessage],
        request_id: str,
        thread_id: str,
        model: str,
        writer: TraceWriter | None = None,
    ) -> None:
        self._ctx = ctx
        self._messages = messages
        self.request_id = request_id  # 这一次 HTTP，服务端签发
        self.thread_id = thread_id  # 这一段对话，客户端可传
        self._model = model
        self._writer = writer
        # 墙钟给 JSONL 的 ts；monotonic 只用来算耗时，不受系统改时间影响。
        self._started_wall = datetime.now(CST)
        self._started = time.monotonic()
        self._first_token_at: float | None = None
        self._finished = False  # finish 已调用，outcome 锁定
        self._written = False  # flush 已进入，禁止再追加第二行
        self._outcome: str | None = None
        self._error: dict[str, str] | None = None
        self._phases: list[str] = ["planning"]  # 创建即处于规划；工具开始才进入 executing
        self._tools: list[_ToolCall] = []
        self._by_run: dict[str, _ToolCall] = {}  # run_id → 同一次工具的 start/end 配上
        self._token_emitted = False
        self._turn_kind = "message"
        self._resume: dict[str, Any] | None = None
        self._interrupt_type: str | None = None
        self._interrupted = False
        self._write_fallback = False
        self._rubric: dict[str, Any] | None = None

    def _phase(self, name: str) -> None:
        """阶段只追加新名字，连续重复的不记。顺序来自可观察事件，不读中间件 state。"""
        if not self._phases or self._phases[-1] != name:
            self._phases.append(name)

    def tool_start(self, name: str, run_id: str, args: Any) -> None:
        """适配器看到 on_tool_start 时调用。参数在这里就打码截断。"""
        call = _ToolCall(
            name=name,
            args=safe_preview(args, PREVIEW_ARGS),
            started_at=time.monotonic(),
            run_id=run_id,
        )
        self._tools.append(call)
        if run_id:
            self._by_run[run_id] = call
        self._phase("executing")

    def tool_end(
        self,
        name: str,
        run_id: str,
        *,
        ok: bool,
        error_code: str | None,
        result: Any,
    ) -> None:
        """适配器看到 on_tool_end 时调用。

        ok=False 只表示这次工具失败（例如 BUSINESS_ERROR），整轮仍可能 success。
        找不到对应的 start（丢了 run_id）就补一条没有耗时的记录，避免开始和结束对不上时整段工具消失。
        """
        call = self._by_run.get(run_id) if run_id else None
        if call is None:
            call = _ToolCall(
                name=name,
                args="",
                started_at=time.monotonic(),
                run_id=run_id,
            )
            self._tools.append(call)
            latency = None
        else:
            latency = int((time.monotonic() - call.started_at) * 1000)
        call.status = "done" if ok else "error"
        call.latency_ms = latency
        call.result_preview = safe_preview(result, PREVIEW_RESULT)
        call.error_code = error_code

    def run_metadata(self) -> dict[str, str]:
        """给 LangSmith 的每轮元数据。

        只放可过滤的短标识：不放 token、不放明文 user_id。
        """
        return {
            "request_id": self.request_id,
            "thread_id": self.thread_id,
            "turn_kind": self._turn_kind,
            "role": self._ctx.role,
            "user_fp": hashlib.sha256(
                str(self._ctx.user_id).encode("utf-8")
            ).hexdigest()[:12],
        }

    def mark_turn(self, kind: str, resume: Any = None) -> None:
        """记下这一轮是普通消息还是恢复。resume 只留类型和有没有附言，不留正文。"""
        self._turn_kind = kind
        if resume is None:
            self._resume = None
            return
        args = getattr(resume, "args", None) or {}
        self._resume = {
            "type": getattr(resume, "type", ""),
            "has_message": bool(getattr(resume, "message", None)),
            "args_keys": sorted(str(key) for key in args)[:20],
        }

    def mark_interrupt(self, interrupt_type: str, allowed: list[str]) -> None:
        self._interrupt_type = interrupt_type
        self._interrupted = True
        self._allowed = list(allowed)
        self._phase("awaiting_confirmation")

    def mark_write_fallback(self) -> None:
        self._write_fallback = True

    def mark_rubric_event(self, event: dict[str, Any]) -> None:
        """一次评分回调 → trace 摘要。只留结果、轮次、失败准则名。"""
        # flush 已经落盘后不能再改文件；直接忽略，避免内存与文件不一致。
        if self._written or not isinstance(event, dict):
            return

        try:
            items = list(event.get("criteria") or [])
        except TypeError:
            items = []

        failed: list[str] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            failed.append(name[:80])
            if len(failed) >= 10:
                break

        try:
            iteration = int(event.get("iteration") or 0)
        except (TypeError, ValueError):
            iteration = 0

        self._rubric = {
            "result": str(event.get("result") or "")[:40],
            "iteration": iteration,
            "failed": failed,
        }

    def mark_rubric(self, events: list[dict[str, Any]]) -> None:
        """批量兼容入口：只取最后一次评估。"""
        if events:
            self.mark_rubric_event(events[-1])

    def mark_token(self) -> None:
        """主图真的吐出正文时调用。只记「有没有、第一次在第几毫秒」，不记正文。"""
        if self._first_token_at is None:
            self._first_token_at = time.monotonic()
        self._token_emitted = True

    def finish(
        self,
        outcome: str,
        error_code: str | None = None,
        message: str | None = None,
    ) -> None:
        """只认第一次 finish，避免 finally 把 error 覆盖成 success。

        success 补上 result 阶段。其它结局把还在 running 的工具收成 aborted，
        这样中途断开不会留下一条看起来还在执行的工具。
        """
        if self._finished:
            return
        self._finished = True
        self._outcome = outcome
        if outcome == "success":
            self._phase("result")
            self._error = None
        elif outcome == "interrupted":
            self._interrupted = True
            self._error = None
            self._phase("awaiting_confirmation")
        elif error_code or message:
            self._error = {
                "code": error_code or "AGENT_RUNTIME_ERROR",
                "message": safe_preview(message or "", PREVIEW_ERROR),
            }
        if outcome == "interrupted":
            from harness_engineering.agent.tool_contract import WRITE_TOOLS

            for call in self._tools:
                if call.status != "running":
                    continue
                call.status = "pending_approval" if call.name in WRITE_TOOLS else "aborted"
        elif outcome != "success":
            for call in self._tools:
                if call.status == "running":
                    call.status = "aborted"

    def record(self) -> dict[str, Any]:
        """拼出即将落盘的那一行。input_messages 只留最后一条 user，不含历史和模型全文。"""
        last_user = ""
        for msg in reversed(self._messages):
            if msg.role == "user":
                last_user = msg.content
                break
        duration_ms = int((time.monotonic() - self._started) * 1000)
        first_token_ms = None
        if self._first_token_at is not None:
            first_token_ms = int((self._first_token_at - self._started) * 1000)
        return {
            "schema_version": 1,
            "ts": self._started_wall.isoformat(timespec="milliseconds"),
            "request_id": self.request_id,
            "thread_id": self.thread_id,
            "user_id": self._ctx.user_id,
            "username": self._ctx.username,
            "role": self._ctx.role,
            "model": self._model,
            "input_message_count": len(self._messages),
            "input_messages": [
                {"role": "user", "content": safe_preview(last_user, PREVIEW_INPUT)}
            ]
            if last_user
            else [],
            "phase_events": list(self._phases),
            "tool_calls": [
                {
                    "name": call.name,
                    "args": call.args,
                    "status": call.status,
                    "latency_ms": call.latency_ms,
                    "result_preview": call.result_preview,
                    "error_code": call.error_code,
                }
                for call in self._tools
            ],
            "outcome": self._outcome,
            "error": self._error,
            "duration_ms": duration_ms,
            "first_token_ms": first_token_ms,
            "token_emitted": self._token_emitted,
            "turn_kind": self._turn_kind,
            "resume": self._resume,
            "interrupt_type": self._interrupt_type,
            "interrupted": self._interrupted,
            "write_fallback": self._write_fallback,
            "rubric": self._rubric,
        }

    async def flush(self) -> None:
        """幂等落盘。未 finish 则按 cancelled 收尾，避免异常退出记成成功。

        _written 在真正 write 之前就置真：超时或写失败后，ai.py 的 finally 再进来也不会追加第二行。
        writer 关掉或没挂上时，收集仍然完成，只是不创建文件。
        """
        if self._written:
            return
        # 先置位，避免超时/失败后 finally 再追加一行
        self._written = True
        if not self._finished:
            self.finish("cancelled", "CANCELLED", "未正常收尾")
        writer = self._writer
        if writer is None or not writer.enabled:
            return
        try:
            await writer.write(self.record())
        except Exception:
            logger.warning(
                "trace flush failed request=%s", self.request_id, exc_info=True
            )


class TraceWriter:
    """把一行 JSON 追加到按日切分的文件。多轮并发共用这一把线程锁。"""

    def __init__(self, directory: Path, *, enabled: bool = True) -> None:
        self._dir = directory.resolve()
        # 上传目录和静态目录会被 HTTP 直接访问，trace 里有用户问题，不能放进去。
        if enabled and self._is_forbidden(self._dir):
            logger.error("trace dir is under uploads/static, disabled: %s", self._dir)
            enabled = False
        self.enabled = enabled
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls) -> TraceWriter:
        """LAB_AGENT_TRACE_ENABLED 默认 true；目录未设则用 backend/data/agent/traces。"""
        enabled = _env_bool("LAB_AGENT_TRACE_ENABLED", True)
        raw = os.getenv("LAB_AGENT_TRACE_DIR", "").strip()
        directory = Path(raw) if raw else BASE_DIR / "data" / "agent" / "traces"
        if not directory.is_absolute():
            directory = BASE_DIR / directory
        return cls(directory, enabled=enabled)

    def _is_forbidden(self, path: Path) -> bool:
        """目录本身或任一上级是 uploads / static 时拒绝启用。"""
        roots = [UPLOAD_DIR.resolve(), (BASE_DIR / "static").resolve()]
        return any(path == root or root in path.parents for root in roots)

    async def write(self, record: dict[str, Any]) -> None:
        """序列化失败或磁盘失败都只告警。OSError 在这里吞掉，不抛回 SSE。"""
        if not self.enabled:
            return
        try:
            line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        except (TypeError, ValueError):
            logger.warning("trace serialize failed path=%s", self._dir)
            return
        try:
            # 追加是阻塞 IO，丢到线程里，避免卡住事件循环上的其它请求。
            await asyncio.to_thread(self._append_line, line)
        except OSError:
            logger.warning("trace append failed path=%s", self._dir)

    def _append_line(self, line: str) -> None:
        """线程里执行：建目录、按当天日期打开 jsonl、追加一行。锁住的是写文件，不是整轮请求。"""
        path = self._dir / f"{datetime.now(CST):%Y-%m-%d}.jsonl"
        with self._lock:
            self._dir.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8", newline="\n") as f:
                f.write(line)


def get_trace_writer() -> TraceWriter:
    """懒加载单例；初始化失败则返回关闭的 writer，不向路由抛异常。"""
    global _writer
    if _writer is None:
        try:
            _writer = TraceWriter.from_env()
        except Exception:
            logger.exception("trace writer init failed")
            _writer = TraceWriter(BASE_DIR / "data" / "agent" / "traces", enabled=False)
    return _writer


def reset_trace_writer() -> None:
    """测试改环境变量后丢弃旧单例。业务代码不调用。"""
    global _writer
    _writer = None
