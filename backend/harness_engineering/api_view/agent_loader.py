"""按用户 + 服务器日期 + token 指纹缓存 Agent 实例。

调用链（见 app/api/ai.py）：
  get_agent_loader()  → 进程内一个 AgentLoader（单例）
  loader.get(ctx, token) → 命中缓存则复用，否则 builder 新建
  builder 一般是 create_main_agent
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from harness_engineering.agent.schema import LabContext

logger = logging.getLogger("lab_agent.api_view.loader")


@dataclass
class _Entry:
    """缓存里的一条记录：Agent 本体 + 指纹 + 写入时间。"""

    agent: Any
    token_fp: str
    created_at: float


class AgentLoader:
    """进程内 LRU + TTL 的 Agent 缓存器。

    注意两层「唯一」别混：
    - AgentLoader 本身：通常由 get_agent_loader() 做成进程单例（一本账）。
    - 缓存里的 Agent：按 key 存多份——
        同一用户 + 同一天 + 同一 token → TTL 内复用同一 Agent
        换用户 / 跨天 / token 变了（重登）→ 新 key → 新 Agent

    满员时按 LRU 踢「最久没用」的；过期按 TTL 丢弃。
    缓存里的 Agent 过期或被淘汰之后，对话并不会因此被保存下来。
    """

    def __init__(
        self,
        builder: Callable[[LabContext, str], Awaitable[Any]],
        *,
        ttl_seconds: float = 300,
        max_entries: int = 50,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        # 缓存未命中时真正造 Agent 的函数（如 create_main_agent）
        self._builder = builder
        self._ttl = ttl_seconds
        self._max = max_entries
        # 可注入假时钟，单测里拨时间测过期
        self._clock = clock

        # Agent缓存池：OrderedDict：队尾=最近用过；队头=最久未用（LRU 淘汰用），与下面是同一套key 
        self._cache: OrderedDict[str, _Entry] = OrderedDict()
        # 每个 key 一把锁：同用户别并发重复 create_main_agent
        self._locks: dict[str, asyncio.Lock] = {}

        # 总锁：只保护「改 _locks / 写缓存+淘汰」这类共享结构，范围要短
        self._guard = asyncio.Lock()  # 全局唯一的锁

    @staticmethod
    def cache_key(user_id: int, token: str, today: str) -> str:
        """
        _cache 里每一份 Agent 对应的那把钥匙：一个agent对应着一把锁lock
        
        user_id + 日期 + token 指纹；不存原文 token，只留短哈希。

        日期放进 key，跨天后提示词里的「今天」才会跟着重建。
        token 指纹仍是最后一段，_Entry 用 rsplit 取它。
        """
        fp = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
        return f"{user_id}:{today}:{fp}"

    async def get(self, ctx: LabContext, token: str) -> Any:
        """取或建 Agent：有且未过期则返回缓存，否则 await builder。"""
        key = self.cache_key(ctx.user_id, token, ctx.today)

        # 先拿到（或创建）该 key 的锁；_guard 只罩住对 _locks 字典的改动
        async with self._guard:
            lock = self._locks.setdefault(key, asyncio.Lock())

        async with lock:
            entry = self._cache.get(key)
            if entry is not None:
                if self._clock() - entry.created_at < self._ttl:
                    # 命中：挪到队尾，表示「刚用过」，满员时优先留它
                    self._cache.move_to_end(key)
                    logger.debug("agent cache hit key=%s", key)
                    return entry.agent

                # 过期当没有
                self._cache.pop(key, None)
                logger.debug("agent cache expired key=%s", key)

            # 异步建造（连 MCP / 装工具等 IO）；失败抛错则不会走到下面的存缓存
            agent = await self._builder(ctx, token)

            async with self._guard:
                self._cache[key] = _Entry(
                    agent, key.rsplit(":", 1)[-1], self._clock()
                )
                self._cache.move_to_end(key)

                # 超上限：从队头踢最久未用的，并清掉对应 per-key 锁
                while len(self._cache) > self._max:
                    old_key, _ = self._cache.popitem(last=False)
                    self._locks.pop(old_key, None)
                    logger.debug("agent cache evict key=%s", old_key)
            logger.debug("agent cache store key=%s", key)

            return agent

    def invalidate(self, ctx: LabContext, token: str) -> None:
        """主动失效（如鉴权过期），下次 get 会重建。

        必须用这一轮 ctx.today。一轮对话跨过午夜时，重新取「现在」会拼出新 key，清不掉该清的缓存。
        """
        key = self.cache_key(ctx.user_id, token, ctx.today)
        self._cache.pop(key, None)
        self._locks.pop(key, None)
        logger.debug("agent cache invalidate key=%s", key)

    def clear(self) -> None:
        """清空全部缓存（测试或运维用）。"""
        self._cache.clear()
        self._locks.clear()
