"""L3.1 ChatRequest.client 兼容字段；L5.0 ChatRequest 不再承载 resume。"""

import pytest
from pydantic import ValidationError

from app.schemas.ai import ChatMessage, ChatRequest, ResumeDecision


def _messages():
    return [ChatMessage(role="user", content="你好")]


def test_old_body_without_client_is_valid():
    req = ChatRequest(messages=_messages())
    assert req.client is None


def test_l3_client_is_valid():
    req = ChatRequest(messages=_messages(), client="l3")
    assert req.client == "l3"


def test_unknown_client_is_rejected():
    with pytest.raises(ValidationError):
        ChatRequest(messages=_messages(), client="l4")


def test_null_client_is_valid():
    req = ChatRequest(messages=_messages(), client=None)
    assert req.client is None


def test_client_does_not_bypass_message_validation():
    with pytest.raises(ValidationError):
        ChatRequest(messages=[], client="l3")


def test_chat_request_rejects_resume_field():
    with pytest.raises(ValidationError):
        ChatRequest(
            messages=_messages(),
            thread_id="abc",
            resume=ResumeDecision(type="reject"),
            client="l3",
        )


def test_resume_decision_does_not_accept_client():
    with pytest.raises(ValidationError):
        ResumeDecision(type="approve", client="l3")


def test_resume_approve_rejects_message():
    with pytest.raises(ValidationError):
        ResumeDecision(type="approve", message="附言")


def test_resume_edit_requires_args():
    with pytest.raises(ValidationError):
        ResumeDecision(type="edit")
