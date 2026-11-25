"""TurnTrace / TraceWriter 单元测试。"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.schemas.ai import ChatMessage
from harness_engineering.agent.schema import LabContext
from harness_engineering.api_view.trace_recorder import (
    TurnTrace,
    TraceWriter,
    reset_trace_writer,
    safe_preview,
)


def _run(coro):
    return asyncio.run(coro)


def _ctx() -> LabContext:
    return LabContext(
        user_id=3, username="student1", name="甲", role="student", today="2026-11-19"
    )


def _msgs() -> list[ChatMessage]:
    return [
        ChatMessage(role="user", content="第一条"),
        ChatMessage(role="assistant", content="忽略我"),
        ChatMessage(role="user", content="我有哪些培训记录"),
    ]


def _trace(writer=None, messages=None) -> TurnTrace:
    return TurnTrace(
        ctx=_ctx(),
        messages=messages or _msgs(),
        request_id="req1",
        thread_id="thr1",
        model="mock-model",
        writer=writer,
    )


def test_success_record_fields():
    trace = _trace()
    trace.tool_start("lab_list", "r1", {"page": 1})
    trace.tool_end("lab_list", "r1", ok=True, error_code=None, result={"total": 1})
    trace.mark_token()
    trace.finish("success")
    rec = trace.record()
    assert rec["outcome"] == "success"
    assert rec["error"] is None
    assert rec["phase_events"] == ["planning", "executing", "result"]
    assert rec["duration_ms"] >= 0
    assert rec["token_emitted"] is True
    assert rec["input_message_count"] == 3
    assert rec["input_messages"] == [{"role": "user", "content": "我有哪些培训记录"}]
    assert rec["tool_calls"][0]["status"] == "done"
    assert rec["tool_calls"][0]["latency_ms"] is not None
    assert rec["schema_version"] == 1
    assert rec["write_fallback"] is False
    assert rec["rubric"] is None


def test_mark_rubric_event_summary():
    # event.criteria 已是 RubricRecorder 过滤后的失败项（仅 name/gap）
    trace = _trace()
    trace.mark_rubric_event(
        {
            "result": "needs_revision",
            "iteration": 0,
            "criteria": [
                {"name": "11. 写结果必须来自成功工具", "gap": "SECRET_GAP"},
            ],
            "explanation": "SECRET_EXPLANATION",
        }
    )
    rec = trace.record()
    assert rec["rubric"] == {
        "result": "needs_revision",
        "iteration": 0,
        "failed": ["11. 写结果必须来自成功工具"],
    }
    blob = json.dumps(rec, ensure_ascii=False)
    assert "SECRET_GAP" not in blob
    assert "SECRET_EXPLANATION" not in blob
    assert "explanation" not in blob
    assert "gap" not in blob


def test_mark_rubric_event_truncates_failed():
    trace = _trace()
    long_name = "x" * 120
    criteria = [{"name": f"{i}-{long_name}", "gap": "g"} for i in range(11)]
    trace.mark_rubric_event(
        {"result": "needs_revision", "iteration": 1, "criteria": criteria}
    )
    failed = trace.record()["rubric"]["failed"]
    assert len(failed) == 10
    assert all(len(name) <= 80 for name in failed)


def test_mark_rubric_takes_last_event():
    trace = _trace()
    trace.mark_rubric(
        [
            {"result": "first", "iteration": 0, "criteria": []},
            {
                "result": "second",
                "iteration": 1,
                "criteria": [{"name": "准则A", "gap": "x"}],
            },
        ]
    )
    assert trace.record()["rubric"]["result"] == "second"
    assert trace.record()["rubric"]["failed"] == ["准则A"]


def test_mark_rubric_after_flush_ignored(tmp_path):
    writer = TraceWriter(tmp_path, enabled=True)
    trace = _trace(writer)
    trace.finish("success")
    _run(trace.flush())
    before = json.loads(next(tmp_path.glob("*.jsonl")).read_text(encoding="utf-8"))
    trace.mark_rubric_event(
        {
            "result": "needs_revision",
            "iteration": 0,
            "criteria": [{"name": "晚到", "gap": "x"}],
        }
    )
    assert trace.record()["rubric"] is None
    after = json.loads(next(tmp_path.glob("*.jsonl")).read_text(encoding="utf-8"))
    assert after == before
    assert after["rubric"] is None


def test_input_truncated():
    long = "字" * 600
    trace = _trace(messages=[ChatMessage(role="user", content=long)])
    trace.finish("success")
    content = trace.record()["input_messages"][0]["content"]
    assert len(content) <= 501
    assert content.endswith("…")


def test_unfinished_tool_aborted_on_error():
    trace = _trace()
    trace.tool_start("lab_list", "r1", {})
    trace.finish("error", "AGENT_UNAVAILABLE", "缺工具")
    call = trace.record()["tool_calls"][0]
    assert call["status"] == "aborted"
    assert trace.record()["error"]["code"] == "AGENT_UNAVAILABLE"
    assert "Traceback" not in trace.record()["error"]["message"]


def test_owner_fields_and_ab_previews_do_not_mix():
    """顶层 user_id 是评测归属；工具预览只放投影后的本人结果。"""
    trace_a = _trace()
    trace_a.tool_end(
        "reservation_list_mine",
        "r1",
        ok=True,
        error_code=None,
        result={"items": [{"id": 101, "lab_name": "甲实验室", "status_text": "已通过"}]},
    )
    rec_a = trace_a.record()
    assert rec_a["user_id"] == 3
    preview_a = rec_a["tool_calls"][0]["result_preview"]
    assert "甲实验室" in preview_a
    assert "乙实验室" not in preview_a
    assert "user_id" not in preview_a
    assert "user_name" not in preview_a

    other = TurnTrace(
        ctx=LabContext(
            user_id=8, username="student2", name="乙", role="student", today="2026-11-19"
        ),
        messages=_msgs(),
        request_id="req-b",
        thread_id="thr-b",
        model="mock-model",
    )
    other.tool_end(
        "reservation_list_mine",
        "r2",
        ok=True,
        error_code=None,
        result={"items": [{"id": 201, "lab_name": "乙实验室"}]},
    )
    assert other.record()["user_id"] == 8
    assert other.record()["request_id"] != rec_a["request_id"]
    assert "甲实验室" not in other.record()["tool_calls"][0]["result_preview"]


def test_redact_token_bearer_jwt():
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJ1c2VyX2lkIjoxfQ.signaturepart"
    text = safe_preview(
        {"page": 1, "token": "secret", "note": f"Bearer abc.{jwt}"},
        500,
    )
    assert "secret" not in text
    assert "***" in text
    assert "Bearer ***" in text or "***" in text
    assert jwt not in text


def test_finish_idempotent():
    trace = _trace()
    trace.finish("error", "EMPTY_ANSWER", "空")
    trace.finish("success")
    assert trace.record()["outcome"] == "error"


def test_flush_once(tmp_path):
    writer = TraceWriter(tmp_path, enabled=True)
    trace = _trace(writer)
    trace.finish("success")
    _run(trace.flush())
    _run(trace.flush())
    files = list(tmp_path.glob("*.jsonl"))
    assert len(files) == 1
    lines = files[0].read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1


def test_flush_without_finish_is_cancelled(tmp_path):
    writer = TraceWriter(tmp_path, enabled=True)
    trace = _trace(writer)
    _run(trace.flush())
    rec = json.loads(next(tmp_path.glob("*.jsonl")).read_text(encoding="utf-8"))
    assert rec["outcome"] == "cancelled"


def test_writer_disabled_no_dir(tmp_path):
    target = tmp_path / "nope"
    writer = TraceWriter(target, enabled=False)
    _run(writer.write({"a": 1}))
    assert not target.exists()


def test_writer_concurrent(tmp_path):
    writer = TraceWriter(tmp_path, enabled=True)

    async def run():
        await asyncio.gather(*[writer.write({"i": i}) for i in range(20)])

    _run(run())
    lines = next(tmp_path.glob("*.jsonl")).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 20
    assert all(json.loads(line) for line in lines)


def test_writer_oserror_swallowed(tmp_path, monkeypatch):
    writer = TraceWriter(tmp_path, enabled=True)

    def boom(line):
        raise OSError("disk")

    monkeypatch.setattr(writer, "_append_line", boom)
    _run(writer.write({"a": 1}))


def test_forbidden_uploads(monkeypatch):
    from app.config import UPLOAD_DIR

    writer = TraceWriter(UPLOAD_DIR / "traces", enabled=True)
    assert writer.enabled is False


def test_default_dir_not_uploads(monkeypatch):
    monkeypatch.delenv("LAB_AGENT_TRACE_DIR", raising=False)
    monkeypatch.setenv("LAB_AGENT_TRACE_ENABLED", "true")
    reset_trace_writer()
    writer = TraceWriter.from_env()
    assert "uploads" not in str(writer._dir).replace("\\", "/").split("/")


def test_turn_kind_message_default():
    rec = _trace().record()
    assert rec["turn_kind"] == "message"
    assert rec["resume"] is None


def test_turn_kind_resume_no_message_text():
    from app.schemas.ai import ResumeDecision

    trace = _trace()
    trace.mark_turn("resume", ResumeDecision(type="reject", message="改成 3 人"))
    rec = trace.record()
    assert rec["resume"]["type"] == "reject"
    assert rec["resume"]["has_message"] is True
    assert rec["resume"]["args_keys"] == []
    blob = json.dumps(rec, ensure_ascii=False)
    assert "改成 3 人" not in blob


def test_mark_interrupt_and_finish():
    trace = _trace()
    trace.mark_interrupt("reservation_create", ["approve", "reject"])
    trace.finish("interrupted")
    rec = trace.record()
    assert rec["outcome"] == "interrupted"
    assert rec["error"] is None
    assert rec["interrupted"] is True
    assert rec["interrupt_type"] == "reservation_create"
    assert "awaiting_confirmation" in rec["phase_events"]


def test_interrupt_keeps_write_tool_pending():
    trace = _trace()
    trace.tool_start("reservation_create", "w1", {"lab_id": 1})
    trace.tool_start("lab_list", "r1", {})
    trace.mark_interrupt("reservation_create", ["approve", "reject"])
    trace.finish("interrupted")
    by_name = {c["name"]: c["status"] for c in trace.record()["tool_calls"]}
    assert by_name["reservation_create"] == "pending_approval"
    assert by_name["lab_list"] == "aborted"


def test_write_fallback_flag():
    trace = _trace()
    trace.mark_write_fallback()
    assert trace.record()["write_fallback"] is True


def test_finish_interrupted_idempotent():
    trace = _trace()
    trace.finish("interrupted")
    trace.finish("success")
    assert trace.record()["outcome"] == "interrupted"


def test_record_has_no_summary():
    trace = _trace()
    trace.mark_interrupt("reservation_create", ["approve", "reject"])
    rec = trace.record()
    assert "summary" not in rec
    blob = json.dumps(rec, ensure_ascii=False)
    assert "请核对预约" not in blob
