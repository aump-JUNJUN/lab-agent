"""同一条 thread 的恢复和普通对话串行。拿不到锁就 THREAD_BUSY，不排队挂住 HTTP。

按 checkpoint_key（用户id:thread_id）分锁。不同用户、不同会话互不堵塞。
假定服务跑在单个长期事件循环上（uvicorn 常态）；测试换 loop 前调用
reset_thread_locks_for_tests() 清空即可。

典型场景：连点批准、双标签、弱网重试、上一轮 SSE 未结束又发消息。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass


class ThreadBusy(RuntimeError):
    """同一 thread 已有一个 turn 在跑。"""


@dataclass
class _Entry:
    lock: asyncio.Lock
    refs: int


# 单事件循环内：只按会话 key 分锁。
_locks: dict[str, _Entry] = {}


@asynccontextmanager
async def thread_turn(key: str, *, timeout: float = 5.0):
    """占用一条会话的一轮。timeout 内拿不到锁则抛 ThreadBusy。"""
    entry = _locks.get(key)
    if entry is None:
        entry = _locks[key] = _Entry(asyncio.Lock(), 0)
    entry.refs += 1
    acquired = False
    try:
        try:
            await asyncio.wait_for(entry.lock.acquire(), timeout=timeout) # 其本质是为了业务场景设置的锁
            acquired = True
        except TimeoutError as exc:
            raise ThreadBusy(key) from exc
        
        yield
        
    finally:
        if acquired:
            entry.lock.release()
        entry.refs -= 1
        if entry.refs <= 0:
            _locks.pop(key, None)


def reset_thread_locks_for_tests() -> None:
    """测试里每次 asyncio.run 换 loop 前清空，避免残留旧 Lock。"""
    _locks.clear()
