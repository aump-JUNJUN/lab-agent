"""HTTP ↔ Agent 接入层的入口。

这里不处理 SSE，也不读写 SQLite。它只负责两件事：

1. 进程里只放一个 AgentLoader。缓存按「用户 + 当天日期 + token 指纹」复用 Agent，
   不按 thread 复用。同一用户的多条会话共用一个 Agent，会话状态靠请求里的
   thread key 分开。
2. 造 Agent 时把进程级 checkpointer 传进去。saver 不放进缓存 key，Agent 被
   TTL 或 LRU 淘汰后，下次重建 Agent，已落盘的会话还在。

调用链（见 app/api/ai.py）：

    get_agent_loader()
      → 第一次调用才创建 AgentLoader
      → loader.get(ctx, token)
           → 未命中时走下面的 _build
           → create_main_agent(..., checkpointer=get_checkpointer())

get_checkpointer() 在开关关闭时返回 None，行为和 L1 一样，不落盘。
开关开了但还没初始化，或初始化失败，它抛 CheckpointUnavailable。
这个异常是 AgentUnavailable 的子类，ai.py 现有的捕获会把它收成
CHECKPOINTER_UNAVAILABLE，不会静默降级成「没有存档继续聊」。
"""

from __future__ import annotations

from harness_engineering.api_view.agent_loader import AgentLoader

# 进程内唯一的 loader。None 表示还没人要过 Agent，先不创建。
_agent_loader: AgentLoader | None = None


def get_agent_loader() -> AgentLoader:
    """返回进程里那一个 AgentLoader。第一次调用才创建。

    不在模块导入时创建：import 本包的测试和脚本不一定要连模型、MCP。
    create_main_agent 也因此放在函数里，避免一导入就拉起 deepagents。
    """
    global _agent_loader

    if _agent_loader is None:
        # 两个导入都推迟到真正要造 Agent 的时候。
        # checkpointer 模块本身不连 SQLite；连库发生在 lifespan 里的 init。
        from harness_engineering.agent.main_agent import create_main_agent
        from harness_engineering.api_view.checkpointer import get_checkpointer

        async def _build(ctx, token):
            """AgentLoader 的 builder 只收 (ctx, token)。checkpointer 在闭包里补上。

            每次缓存未命中都会再取一次 saver，取到的仍是进程里那同一个对象。
            不要把 thread_id 放进缓存 key，否则每个会话都要重建 Agent 和 MCP 连接。
            """
            return await create_main_agent(
                ctx,
                token,  # token 是用户登录的凭证，用于验证用户身份，在用户登录时生成，并返回给用户
                checkpointer=get_checkpointer(),
            )

        _agent_loader = AgentLoader(builder=_build)

    return _agent_loader


class _LoaderProxy:
    """给旧文档里的 agent_loader.xxx 留的别名。

    第一次访问属性才调用 get_agent_loader()。写成普通全局变量的话，
    import 本包就会立刻创建 loader。
    """

    def __getattr__(self, name: str):
        return getattr(get_agent_loader(), name)


agent_loader = _LoaderProxy()

__all__ = ["AgentLoader", "agent_loader", "get_agent_loader"]
