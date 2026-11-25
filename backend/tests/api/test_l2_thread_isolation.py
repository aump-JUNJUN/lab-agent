"""A/B 同公开 thread_id 不串档。"""

from __future__ import annotations

import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from app.config import settings
from tests.api.support import (
    build_app,
    login,
    make_pending,
    make_student,
    parse_sse,
    patch_loader,
    patch_pending,
)


class _OkAgent:
    def __init__(self):
        self.last_config = None
        self.inputs = None

    async def aget_state(self, config):
        self.last_config = config
        return SimpleNamespace(values={}, interrupts=(), created_at=None)

    async def astream(self, inputs, **kwargs):
        self.inputs = inputs
        self.last_config = kwargs.get("config")
        yield (
            (),
            "messages",
            (
                AIMessage(content="B侧回答"),
                {"langgraph_checkpoint_ns": "", "langgraph_node": "model"},
            ),
        )


class _OkLoader:
    def __init__(self):
        self.agent = _OkAgent()

    async def get(self, ctx, token):
        return self.agent

    def invalidate(self, ctx, token):
        return None


def _on():
    settings.LAB_AGENT_ENABLED = True
    settings.LAB_AGENT_WRITE_ENABLED = True
    settings.LAB_AGENT_WRITE_HTTP_ENABLED = True
    settings.LAB_AGENT_CHECKPOINTER_ENABLED = True


def _off():
    settings.LAB_AGENT_ENABLED = False
    settings.LAB_AGENT_WRITE_ENABLED = False
    settings.LAB_AGENT_WRITE_HTTP_ENABLED = False
    settings.LAB_AGENT_CHECKPOINTER_ENABLED = None


def test_thread_isolation_same_public_id(db, monkeypatch):
    _on()
    a = make_student(db, username="iso_a")
    b = make_student(db, username="iso_b")
    client = TestClient(build_app(db))
    token_a = login(client, username="iso_a")
    token_b = login(client, username="iso_b")

    secret = "A的化学实验室确认摘要"
    mapping = {
        f"{a.id}:thread-a": make_pending(summary=secret),
        f"{b.id}:thread-a": None,
    }
    patch_pending(monkeypatch, mapping)
    loader = _OkLoader()
    patch_loader(monkeypatch, loader)

    # B 查状态：无 pending，无摘要泄露
    res_b = client.get(
        "/api/ai/chat/thread-a/state",
        headers={"Authorization": f"Bearer {token_b}"},
    )
    data_b = res_b.json()["data"]
    assert data_b["interrupted"] is False
    assert data_b.get("summary", "") == ""
    assert secret not in json.dumps(res_b.json(), ensure_ascii=False)

    # B 恢复：NO_PENDING_INTERRUPT
    with client.stream(
        "POST",
        "/api/ai/chat/thread-a/resume",
        headers={"Authorization": f"Bearer {token_b}"},
        json={"type": "approve"},
    ) as res:
        body = "".join(res.iter_text())
    events = parse_sse(body)
    assert any(e.get("error_code") == "NO_PENDING_INTERRUPT" for e in events)
    assert secret not in body

    # A 仍有 pending
    res_a = client.get(
        "/api/ai/chat/thread-a/state",
        headers={"Authorization": f"Bearer {token_a}"},
    )
    assert res_a.json()["data"]["interrupted"] is True
    assert secret in res_a.json()["data"]["summary"]

    # B 普通聊天：用自己的内部 key，不读 A 的 pending
    # 先清掉 B 侧可能的 pending 映射（已是 None），但 A 仍有；
    # 对 B 发普通消息时，load_pending 按 B 的 key 返回 None，应能聊天。
    with client.stream(
        "POST",
        "/api/ai/chat/stream",
        headers={"Authorization": f"Bearer {token_b}"},
        json={
            "thread_id": "thread-a",
            "messages": [{"role": "user", "content": "你好"}],
            "client": "l3",
        },
    ) as res:
        chat_body = "".join(res.iter_text())
    chat_events = parse_sse(chat_body)
    assert chat_events[-1]["type"] == "done"
    assert secret not in chat_body
    assert loader.agent.last_config["configurable"]["thread_id"] == f"{b.id}:thread-a"

    _off()
