"""中断归一化和恢复翻译。不启动图。"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from app.schemas.ai import ChatRequest, ResumeDecision
from harness_engineering.api_view.interrupts import (
    clean_summary,
    interrupt_expired,
    interrupt_expires_at,
    load_pending_interrupt,
    normalize_interrupts,
    parse_checkpoint_ts,
    synthesize_summary,
    to_langgraph_resume,
    write_fallback_text,
)


class _Item:
    def __init__(self, value, iid="int-1"):
        self.value = value
        self.id = iid


def _create_payload():
    return {
        "action_requests": [
            {
                "name": "reservation_create",
                "args": {
                    "lab_id": 1,
                    "date": "2026-11-24",
                    "start_time": "08:00",
                    "end_time": "10:00",
                    "purpose": "research",
                    "people_count": 2,
                },
            }
        ],
        "review_configs": [
            {
                "action_name": "reservation_create",
                "allowed_decisions": ["approve", "reject", "edit"],
            }
        ],
    }


def test_normalize_strips_edit_and_keeps_summary_fields():
    item = normalize_interrupts([_Item(_create_payload())])
    assert item is not None
    assert item.interrupt_type == "reservation_create"
    assert item.allowed_decisions == ("approve", "reject")
    frame = item.to_frame()
    assert frame["type"] == "interrupt"
    assert "interrupt_id" not in frame
    assert "实验室 ID" in frame["summary"]


def test_multiple_actions_reject_only():
    payload = {
        "action_requests": [
            {"name": "reservation_cancel", "args": {"reservation_id": 1}},
            {"name": "reservation_check_in", "args": {"reservation_id": 2}},
        ],
        "review_configs": [],
    }
    item = normalize_interrupts([_Item(payload)])
    assert item.interrupt_type == "multiple"
    assert item.allowed_decisions == ("reject",)
    with pytest.raises(ValueError):
        to_langgraph_resume(
            ResumeDecision(type="approve"),
            mode="batched",
            interrupt_id="int-1",
            action_count=item.action_count,
        )


def test_unknown_payload_is_reject_only():
    item = normalize_interrupts([_Item({"surprise": True})])
    assert item.interrupt_type == "unknown"
    assert item.allowed_decisions == ("reject",)


def test_approve_resume_shape():
    body = to_langgraph_resume(
        ResumeDecision(type="approve"),
        mode="batched",
        interrupt_id="int-1",
        action_count=1,
    )
    assert body == {"decisions": [{"type": "approve"}]}


def test_edit_is_not_translated():
    with pytest.raises(ValueError):
        to_langgraph_resume(
            ResumeDecision(type="edit", args={"lab_id": 2}),
            mode="batched",
            interrupt_id="int-1",
            action_count=1,
        )


def test_missing_timestamp_expires():
    item = normalize_interrupts([_Item(_create_payload())])
    assert interrupt_expired(
        item,
        now=datetime.now(timezone.utc),
        today="2026-11-24",
        ttl_seconds=900,
    )


def test_cross_day_expires():
    created = datetime.now(timezone.utc) - timedelta(days=1)
    item = normalize_interrupts([_Item(_create_payload())], created_at=created)
    today = datetime.now().astimezone().date().isoformat()
    assert interrupt_expired(item, now=datetime.now(timezone.utc), today=today, ttl_seconds=0)


def test_chat_request_rejects_resume_field():
    """L5.0：恢复只走 /resume；ChatRequest 禁止 resume 字段。"""
    with pytest.raises(ValidationError):
        ChatRequest(
            thread_id="abc",
            resume=ResumeDecision(type="reject", message="改时间"),
        )
    with pytest.raises(ValidationError):
        ChatRequest(
            thread_id="abc",
            messages=[{"role": "user", "content": "你好"}],
            resume=ResumeDecision(type="approve"),
        )


def test_synthesize_does_not_invent_optional_fields():
    text = synthesize_summary(
        "reservation_create",
        {
            "lab_id": 3,
            "date": "2026-11-24",
            "start_time": "08:00",
            "end_time": "09:00",
            "purpose": "class",
            "people_count": 1,
        },
    )
    assert "备注" not in text
    assert "上课" in text


def test_load_pending_interrupt_reads_pending_writes(monkeypatch):
    import asyncio

    from harness_engineering.api_view import checkpointer as cp

    fake = SimpleNamespace(
        pending_writes=(
            ("task", "__interrupt__", (_Item(_create_payload()),)),
        ),
        checkpoint={
            "ts": "2026-11-24T01:00:00Z",
            "channel_values": {},
        },
    )
    monkeypatch.setattr(cp, "load_checkpoint_tuple", AsyncMock(return_value=fake))
    item = asyncio.run(load_pending_interrupt("1:t"))
    assert item is not None
    assert item.interrupt_type == "reservation_create"
    assert item.allowed_decisions == ("approve", "reject")
    assert "实验室 ID" in item.summary


def test_load_pending_interrupt_none(monkeypatch):
    import asyncio

    from harness_engineering.api_view import checkpointer as cp

    monkeypatch.setattr(cp, "load_checkpoint_tuple", AsyncMock(return_value=None))
    assert asyncio.run(load_pending_interrupt("1:t")) is None

    empty = SimpleNamespace(pending_writes=(("t", "messages", []),), checkpoint={})
    monkeypatch.setattr(cp, "load_checkpoint_tuple", AsyncMock(return_value=empty))
    assert asyncio.run(load_pending_interrupt("1:t")) is None


def test_load_pending_interrupt_expired_ts(monkeypatch):
    import asyncio

    from harness_engineering.api_view import checkpointer as cp

    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime(
        "%Y-%m-%dT12:00:00Z"
    )
    fake = SimpleNamespace(
        pending_writes=(("task", "__interrupt__", (_Item(_create_payload()),)),),
        checkpoint={"ts": yesterday, "channel_values": {}},
    )
    monkeypatch.setattr(cp, "load_checkpoint_tuple", AsyncMock(return_value=fake))
    item = asyncio.run(load_pending_interrupt("1:t"))
    assert item is not None
    assert item.created_at is not None
    today = datetime.now().astimezone().date().isoformat()
    assert interrupt_expired(
        item, now=datetime.now(timezone.utc), today=today, ttl_seconds=900
    )


def test_write_fallback_unknown():
    text = write_fallback_text(
        [
            {
                "name": "reservation_create",
                "ok": False,
                "error_code": "WRITE_RESULT_UNKNOWN",
            }
        ]
    )
    assert "结果未知" in text
    assert "成功" not in text


def test_write_fallback_success_create():
    text = write_fallback_text(
        [
            {
                "name": "reservation_create",
                "ok": True,
                "src": {"reservation_id": 12, "status_text": "待审核"},
            }
        ]
    )
    assert "12" in text
    assert "待审核" in text


def test_write_fallback_success_cancel():
    text = write_fallback_text(
        [
            {
                "name": "reservation_cancel",
                "ok": True,
                "src": {"id": 9, "status_text": "已取消"},
            }
        ]
    )
    assert "已取消" in text


def test_write_fallback_business_error():
    text = write_fallback_text(
        [
            {
                "name": "reservation_create",
                "ok": False,
                "src": {"message": "时段冲突"},
            }
        ]
    )
    assert "时段冲突" in text


def test_write_fallback_empty():
    assert write_fallback_text([]) == ""
    assert write_fallback_text([{"name": "reservation_create", "ok": False, "src": {}}]) == ""


def test_interrupt_expires_at_ttl_earlier():
    created = datetime.now().astimezone()
    item = normalize_interrupts([_Item(_create_payload())], created_at=created)
    expires = interrupt_expires_at(item, ttl_seconds=60)
    expected = (created + timedelta(seconds=60)).isoformat(timespec="seconds")
    assert expires == expected


def test_interrupt_expires_at_midnight_earlier():
    local = datetime.now().astimezone()
    created = local.replace(hour=23, minute=50, second=0, microsecond=0)
    item = normalize_interrupts([_Item(_create_payload())], created_at=created)
    expires = interrupt_expires_at(item, ttl_seconds=3600)
    midnight = (created.date() + timedelta(days=1)).isoformat()
    assert expires.startswith(midnight)
    assert expires.endswith("00:00:00") or "+00:00" in expires or expires.endswith(":00")


def test_interrupt_expires_at_ttl_zero():
    created = datetime.now().astimezone().replace(hour=10, minute=0, second=0, microsecond=0)
    item = normalize_interrupts([_Item(_create_payload())], created_at=created)
    expires = interrupt_expires_at(item, ttl_seconds=0)
    midnight = (created.date() + timedelta(days=1)).isoformat()
    assert expires.startswith(midnight)


def test_clean_summary_truncates():
    text = clean_summary("字" * 2000)
    assert len(text) <= 801
    assert text.endswith("…")


def test_clean_summary_redacts_bearer_jwt():
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abc"
    text = clean_summary(f"token Bearer abc.def.ghi and {jwt}")
    assert "Bearer ***" in text
    assert "***" in text
    assert jwt not in text


def test_clean_summary_strips_control_chars():
    assert "\x00" not in clean_summary("hello\x00\x07world")
    assert "helloworld" == clean_summary("hello\x00\x07world")


def test_parse_checkpoint_ts_z():
    dt = parse_checkpoint_ts("2026-11-24T01:00:00Z")
    assert dt is not None
    assert dt.tzinfo is not None
    assert dt.utcoffset() == timedelta(0)


def test_parse_checkpoint_ts_naive():
    dt = parse_checkpoint_ts("2026-11-24T01:00:00")
    assert dt is not None
    assert dt.tzinfo == timezone.utc


def test_parse_checkpoint_ts_bad():
    assert parse_checkpoint_ts("not-a-date") is None
    assert parse_checkpoint_ts(None) is None


def test_per_call_resume_shape():
    body = to_langgraph_resume(
        ResumeDecision(type="approve"),
        mode="per_call",
        interrupt_id="abc",
        action_count=1,
    )
    assert body == {"abc": {"type": "approve"}}


def test_per_call_reject_shape():
    body = to_langgraph_resume(
        ResumeDecision(type="reject", message="不要了"),
        mode="per_call",
        interrupt_id="abc",
        action_count=1,
    )
    assert body == {"abc": {"type": "reject", "message": "不要了"}}


def test_reject_message_truncated():
    # schema 已限 200；这里用 model_construct 验证翻译层再截一次。
    decision = ResumeDecision.model_construct(type="reject", message="拒" * 300, args=None)
    body = to_langgraph_resume(
        decision,
        mode="batched",
        interrupt_id="int-1",
        action_count=1,
    )
    assert len(body["decisions"][0]["message"]) == 200


def test_summary_prefers_model_text():
    body = (
        "请核对预约信息：\n"
        "- 实验室 ID：1\n"
        "- 日期：2026-11-24\n"
        "- 时段：08:00–10:00\n"
        "\n确认办理吗？"
    )
    assert len(body) >= 40
    item = normalize_interrupts(
        [_Item(_create_payload())],
        messages=[SimpleNamespace(type="ai", content=body)],
    )
    assert item.summary == clean_summary(body)
    assert item.summary_synthesized is False


def test_summary_short_text_falls_back_to_args():
    item = normalize_interrupts(
        [_Item(_create_payload())],
        messages=[SimpleNamespace(type="ai", content="好的，我来办。")],
    )
    assert "实验室 ID" in item.summary
    assert item.summary_synthesized is True


def test_multiple_actions_action_count():
    payload = {
        "action_requests": [
            {"name": "reservation_cancel", "args": {"reservation_id": 1}},
            {"name": "reservation_check_in", "args": {"reservation_id": 2}},
        ],
        "review_configs": [],
    }
    item = normalize_interrupts([_Item(payload)])
    assert item.interrupt_type == "multiple"
    assert item.action_count == 2
    assert item.allowed_decisions == ("reject",)


def test_unknown_payload_action_count():
    item = normalize_interrupts([_Item({})])
    assert item.interrupt_type == "unknown"
    assert item.action_count == 1
    assert item.allowed_decisions == ("reject",)


def test_missing_fields_filtered():
    fields = [f"field_{i}_{'x' * 50}" for i in range(30)]
    payload = {**_create_payload(), "missing_fields": fields}
    item = normalize_interrupts([_Item(payload)])
    assert len(item.missing_fields) <= 20
    assert all(len(f) <= 40 for f in item.missing_fields)
