"""SSE 帧契约：data: {json}\\n\\n，终止事件后不再追加业务帧。"""

from __future__ import annotations

import json
import re

from app.api.ai import _sse_line


_JWT = re.compile(r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+")


def _parse(frames: list[str]) -> list[dict]:
    events = []
    for frame in frames:
        assert frame.startswith("data: ")
        assert frame.endswith("\n\n")
        assert "event:" not in frame
        events.append(json.loads(frame[len("data: ") :].strip()))
    return events


def test_frames_are_data_json():
    frames = [
        _sse_line({"type": "status", "message": "正在准备…"}),
        _sse_line({"type": "token", "content": "你好"}),
        _sse_line({"type": "done", "thread_id": "abc"}),
    ]
    events = _parse(frames)
    assert events[-1]["type"] == "done"
    assert events[-1]["thread_id"] == "abc"
    blob = "".join(frames)
    assert "Bearer " not in blob
    assert not _JWT.search(blob)


def test_error_is_terminal_shape():
    frame = _sse_line(
        {
            "type": "error",
            "error_code": "AUTH_EXPIRED",
        }
    )
    event = _parse([frame])[0]
    assert event["type"] == "error"
    assert event["error_code"] == "AUTH_EXPIRED"
    assert "message" not in event


def test_interrupt_frame_shape():
    frame = _sse_line(
        {
            "type": "interrupt",
            "interrupt_type": "reservation_create",
            "summary": "请核对",
            "allowed_decisions": ["approve", "reject"],
        }
    )
    assert "event:" not in frame
    event = _parse([frame])[0]
    assert set(event) <= {
        "type",
        "interrupt_type",
        "summary",
        "allowed_decisions",
        "missing_fields",
    }
    assert event["type"] == "interrupt"


def test_done_always_has_interrupted():
    frame = _sse_line(
        {"type": "done", "thread_id": "abc", "interrupted": False}
    )
    event = _parse([frame])[0]
    assert event["thread_id"] == "abc"
    assert event["interrupted"] is False


def test_interrupt_newlines_escaped():
    summary = "第一行\n第二行"
    frame = _sse_line(
        {
            "type": "interrupt",
            "interrupt_type": "reservation_create",
            "summary": summary,
            "allowed_decisions": ["approve", "reject"],
        }
    )
    assert frame.count("\n") == 2  # 仅末尾 \n\n
    assert frame.endswith("\n\n")
    event = _parse([frame])[0]
    assert event["summary"] == summary


def test_error_after_interrupt_not_followed_by_done():
    frames = [
        _sse_line(
            {
                "type": "interrupt",
                "interrupt_type": "reservation_create",
                "summary": "x",
                "allowed_decisions": ["reject"],
            }
        ),
        _sse_line({"type": "error", "error_code": "AGENT_RUNTIME_ERROR"}),
    ]
    events = _parse(frames)
    assert events[-1]["type"] == "error"
    assert not any(e["type"] == "done" for e in events)


def test_no_internal_keys_in_frames():
    frames = [
        _sse_line(
            {
                "type": "interrupt",
                "interrupt_type": "reservation_create",
                "summary": "请核对",
                "allowed_decisions": ["approve", "reject"],
            }
        ),
        _sse_line({"type": "done", "thread_id": "t1", "interrupted": True}),
    ]
    blob = "".join(frames)
    for key in (
        "checkpoint_key",
        "checkpoint_ns",
        "user_id",
        "interrupt_id",
        "description",
    ):
        assert key not in blob


def test_no_jwt_in_interrupt_summary():
    from harness_engineering.api_view.interrupts import clean_summary

    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig"
    summary = clean_summary(f"请核对 Bearer {jwt}\n确认办理吗？")
    frame = _sse_line(
        {
            "type": "interrupt",
            "interrupt_type": "reservation_create",
            "summary": summary,
            "allowed_decisions": ["approve", "reject"],
        }
    )
    assert jwt not in frame
    assert not _JWT.search(frame)
