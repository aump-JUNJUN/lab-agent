"""中断归一化和恢复翻译。不启动图。"""

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from app.schemas.ai import ChatRequest, ResumeDecision
from harness_engineering.api_view.interrupts import (
    interrupt_expired,
    normalize_interrupts,
    synthesize_summary,
    to_langgraph_resume,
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


def test_chat_request_resume_excludes_messages():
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
        {"lab_id": 3, "date": "2026-11-24", "start_time": "08:00", "end_time": "09:00", "purpose": "class", "people_count": 1},
    )
    assert "备注" not in text
    assert "上课" in text
