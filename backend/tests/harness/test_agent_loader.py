"""AgentLoader 单元测试。"""

from __future__ import annotations

import asyncio

import pytest

from harness_engineering.agent.schema import LabContext
from harness_engineering.api_view.agent_loader import AgentLoader


def _run(coro):
    return asyncio.run(coro)


def _ctx(user_id: int = 1, today: str = "2026-11-19") -> LabContext:
    return LabContext(
        user_id=user_id,
        username=f"u{user_id}",
        name="n",
        role="student",
        today=today,
    )


def test_cache_key_has_hash_not_token():
    key = AgentLoader.cache_key(7, "super-secret-token", "2026-11-19")
    assert key.startswith("7:2026-11-19:")
    assert "super-secret-token" not in key
    assert len(key.rsplit(":", 1)[-1]) == 16


def test_cache_key_changes_with_date():
    a = AgentLoader.cache_key(7, "tok", "2026-11-19")
    b = AgentLoader.cache_key(7, "tok", "2026-11-20")
    assert a != b
    assert a.rsplit(":", 1)[-1] == b.rsplit(":", 1)[-1]


def test_new_day_builds_new_agent():
    builds = []

    async def builder(ctx, token):
        builds.append(ctx.today)
        return {"date": ctx.today}

    loader = AgentLoader(builder, ttl_seconds=300)
    a = _run(loader.get(_ctx(today="2026-11-19"), "tok"))
    b = _run(loader.get(_ctx(today="2026-11-19"), "tok"))
    c = _run(loader.get(_ctx(today="2026-11-20"), "tok"))

    assert a is b
    assert c["date"] == "2026-11-20"
    assert builds == ["2026-11-19", "2026-11-20"]


def test_same_user_token_builds_once():
    builds = {"n": 0}

    async def builder(ctx, token):
        builds["n"] += 1
        return {"agent": builds["n"], "token": token}

    clock = {"t": 0.0}
    loader = AgentLoader(builder, ttl_seconds=100, clock=lambda: clock["t"])
    a1 = _run(loader.get(_ctx(1), "tok-a"))
    a2 = _run(loader.get(_ctx(1), "tok-a"))
    assert a1 is a2
    assert builds["n"] == 1


def test_different_user_or_token_isolated():
    builds = []

    async def builder(ctx, token):
        builds.append((ctx.user_id, token))
        return {"id": len(builds)}

    loader = AgentLoader(builder, ttl_seconds=100)
    _run(loader.get(_ctx(1), "t1"))
    _run(loader.get(_ctx(2), "t1"))
    _run(loader.get(_ctx(1), "t2"))
    assert builds == [(1, "t1"), (2, "t1"), (1, "t2")]


def test_ttl_rebuild():
    builds = {"n": 0}

    async def builder(ctx, token):
        builds["n"] += 1
        return builds["n"]

    clock = {"t": 0.0}
    loader = AgentLoader(builder, ttl_seconds=10, clock=lambda: clock["t"])
    assert _run(loader.get(_ctx(), "t")) == 1
    clock["t"] = 11
    assert _run(loader.get(_ctx(), "t")) == 2
    assert builds["n"] == 2


def test_lru_evict():
    builds = []

    async def builder(ctx, token):
        builds.append(token)
        return token

    loader = AgentLoader(builder, ttl_seconds=100, max_entries=2)
    _run(loader.get(_ctx(1), "a"))
    _run(loader.get(_ctx(1), "b"))
    _run(loader.get(_ctx(1), "c"))  # 淘汰 a
    _run(loader.get(_ctx(1), "a"))  # 重建 a
    assert builds.count("a") == 2


def test_build_failure_not_cached():
    calls = {"n": 0}

    async def builder(ctx, token):
        calls["n"] += 1
        raise RuntimeError("boom")

    loader = AgentLoader(builder, ttl_seconds=100)
    with pytest.raises(RuntimeError):
        _run(loader.get(_ctx(), "t"))
    with pytest.raises(RuntimeError):
        _run(loader.get(_ctx(), "t"))
    assert calls["n"] == 2


def test_invalidate():
    builds = {"n": 0}

    async def builder(ctx, token):
        builds["n"] += 1
        return builds["n"]

    loader = AgentLoader(builder, ttl_seconds=100)
    assert _run(loader.get(_ctx(), "t")) == 1
    loader.invalidate(_ctx(), "t")
    assert _run(loader.get(_ctx(), "t")) == 2


def test_same_key_concurrent_builds_once():
    """同 key 并发 get：per-key 锁保证只建一次。"""
    builds = {"n": 0}

    async def builder(ctx, token):
        builds["n"] += 1
        await asyncio.sleep(0.05)
        return {"user_id": ctx.user_id, "n": builds["n"]}

    loader = AgentLoader(builder, ttl_seconds=100)

    async def run():
        results = await asyncio.gather(
            *[loader.get(_ctx(1), "tok-a") for _ in range(10)]
        )
        assert builds["n"] == 1
        assert all(r is results[0] for r in results)

    _run(run())


def test_ab_concurrent_isolated():
    """A/B 并发：两份不同 Agent，不串。"""
    builds = {"n": 0}

    async def builder(ctx, token):
        builds["n"] += 1
        await asyncio.sleep(0.02)
        return {"user_id": ctx.user_id, "token": token}

    loader = AgentLoader(builder, ttl_seconds=100)

    async def run():
        a, b = await asyncio.gather(
            loader.get(_ctx(1), "tok-a"),
            loader.get(_ctx(2), "tok-b"),
        )
        assert a["user_id"] == 1 and b["user_id"] == 2
        assert builds["n"] == 2

    _run(run())
