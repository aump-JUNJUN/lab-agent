"""进程级会话存档。

LangGraph 每走完一个 super-step 就写一份 checkpoint。同一条 thread 上的这些
存档串起来，就是一次对话的状态：主图和子 Agent 都写在这一份里，用
checkpoint_ns 区分位置，不再给子 Agent 单独建 saver。

这份 saver 和 Agent 缓存是分开的：

- AgentLoader 按用户、日期、token 指纹缓存 Agent，TTL 到了就丢掉对象。
- saver 挂在进程上。Agent 被淘汰不影响已经落盘的会话。
- 不在 create_main_agent 里 new saver，否则缓存一淘汰，连接和存档入口一起没了。

两条 id 不要混：

- 公开 thread_id：前端回传，出现在 SSE done 和 trace 里。
- 内部 key：f"{user_id}:{thread_id}"。user_id 只来自 JWT。
  客户端传来的 thread_id 不能直接当 LangGraph 的 thread_id，
  否则两个用户拿同一个公开 id 会写进同一条存档。

开关关掉时本模块不连库，get_checkpointer() 返回 None，对话行为同 L1。
开关开了但初始化失败，只把原因记在 _init_error 里，不让整个业务 API 起不来；
真正要造 Agent 时再抛 CheckpointUnavailable。
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any

from app.config import BASE_DIR, settings
from harness_engineering.agent.schema import AgentUnavailable

logger = logging.getLogger("lab_agent.api_view.checkpointer")

# 公开 thread_id 的字符集。服务端 uuid4().hex 和带连字符的 UUID 都符合。
# 冒号、空格、中文不收，避免和内部 key 的 user_id 前缀缠在一起。
_THREAD_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# 进程内只有这一组状态。不要按请求新建。
_saver: Any | None = None  # AsyncSqliteSaver，关闭开关时保持 None
_conn: Any | None = None  # 显式 aiosqlite 连接，生命周期跟进程而不是跟一次请求
_initialized = False  # True 表示 init 已经做过，无论成功还是失败
_init_error: str | None = None  # 失败原因。None 表示没失败


class CheckpointUnavailable(AgentUnavailable):
    """会话存储不可用。

    继承 AgentUnavailable，是为了让 app/api/ai.py 现有的 except 直接接住：
    SSE 推 error_code=CHECKPOINTER_UNAVAILABLE，不推 done，也不把 Agent 缓存清掉。
    这不是登录失效，重新登录解决不了库打不开。
    """

    def __init__(self, detail: str = "会话存储不可用") -> None:
        super().__init__("CHECKPOINTER_UNAVAILABLE", detail)


def checkpoint_key_for(user_id: int, thread_id: str) -> str:
    """由 JWT 里的用户 id 和公开 thread_id 算出内部 key。

    bool 是 int 的子类，True == 1。不先排除 bool，True 会变成用户 1 的存档。
    非法 id 抛 ValueError，调用方不要拿它去拼 key。
    """
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise ValueError("invalid user_id")
    if not _THREAD_ID_RE.fullmatch(thread_id or ""):
        raise ValueError("invalid thread_id")
    return f"{user_id}:{thread_id}"


def _resolve_path() -> Path:
    """相对路径相对 backend/。绝对路径原样使用，方便测试指向临时目录。"""
    raw = Path(settings.LAB_AGENT_CHECKPOINTER_PATH)
    return raw if raw.is_absolute() else BASE_DIR / raw


async def init_checkpointer() -> None:
    """
    进程启动时调用一次。失败只记录，不抛；取 saver 的时候再 fail closed。

    必须在正在运行的事件循环里调用。AsyncSqliteSaver 构造时会抓住当前 loop，
    所以不能放在模块导入阶段。重复调用直接返回，避免每个请求都 setup() 一次。
    """
    global _saver, _conn, _initialized, _init_error

    if _initialized:
        return

    # 写开关打开却把存档关掉：后面暂停了也没有地方恢复。配置自相矛盾，记失败。
    if settings.LAB_AGENT_WRITE_ENABLED and not settings.checkpointer_enabled:
        _init_error = "写开关已开启，但 checkpointer 被关闭"
        _initialized = True
        logger.error("checkpointer disabled while writes enabled")
        return

    # 写关、存档也关：这是 L1。不建库，后面 get 返回 None。
    if not settings.checkpointer_enabled:
        _saver = None
        _conn = None
        _initialized = True
        logger.info("checkpointer disabled")
        return

    # L2.3 只支持本机 SQLite。换 Postgres 要换实现，不能假装 sqlite 能连上。
    if settings.LAB_AGENT_CHECKPOINTER_BACKEND.lower() != "sqlite":
        _init_error = (
            f"不支持的 checkpointer backend: {settings.LAB_AGENT_CHECKPOINTER_BACKEND}"
        )
        _initialized = True
        logger.error(_init_error)
        return

    path = _resolve_path()
    conn = None
    try:
        # 依赖放在函数里。开关关闭时，导入本模块不必装上这两个包。
        import aiosqlite
        
        """
        AsyncSqliteSaver：也就是你提到的这个，它是基于 SQLite 的异步版本，专门为了配合 Python 的 async/await 异步执行引擎而设计。
        其是针对lang graph中的不同的业务场景实现之一得到的内容。
        """
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

        path.parent.mkdir(parents=True, exist_ok=True)
        # 不用 from_conn_string 的 async with：退出上下文就会关连接，
        # 暂停之后下一个请求就读不到这份存档。
        conn = await aiosqlite.connect(str(path))
        # WAL 让同进程里的读和写少互相堵住。busy_timeout 避免锁一下就失败。
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA busy_timeout=5000")
        await conn.commit()

        saver = AsyncSqliteSaver(conn)
        # 建表和索引都在 setup 里。不调用的话，第一次 aget_tuple 会报表不存在。
        await saver.setup()

        # 库里是对话状态。POSIX 上尽量收成仅本用户可读写；Windows 没有这套权限位。
        if os.name == "posix":
            try:
                os.chmod(path, 0o600)
            except OSError:
                logger.warning("checkpointer chmod failed path=%s", path)

        _saver, _conn, _init_error = saver, conn, None
        # 日志只记路径，不记任何会话内容。
        logger.info("checkpointer ready backend=sqlite path=%s", path)
    except Exception as exc:
        # 连接已经打开但 saver 没建成时，先把连接关掉，避免留下半个文件句柄。
        if conn is not None:
            try:
                await conn.close()
            except Exception:
                logger.warning("checkpointer init cleanup failed", exc_info=True)
        _saver, _conn = None, None
        # 只保留异常类名。磁盘路径可以进日志，异常正文不一定适合再往外传。
        _init_error = f"checkpointer 初始化失败: {exc.__class__.__name__}"
        logger.exception("checkpointer init failed path=%s", path)
    finally:
        # 成功和失败都算「已经初始化过」，避免下一个请求再连一次把错误刷掉。
        _initialized = True


def get_checkpointer() -> Any | None:
    """返回进程里那一个 saver。

    关闭开关：返回 None，create_main_agent 不持久化。
    启用但 init 失败：抛 CheckpointUnavailable，不让「写开着却没有存档」继续跑。
    启用但还没人调用 init：同样抛。这是为了挡住绕过 lifespan 直接造 Agent。
    """
    if _init_error is not None:
        raise CheckpointUnavailable(_init_error)
    if not _initialized and settings.checkpointer_enabled:
        raise CheckpointUnavailable("checkpointer 尚未初始化")
    return _saver


async def close_checkpointer() -> None:
    """关掉连接并允许之后再次 init。连调两次也不抛。

    只清连接和「已初始化」标记。上一次的失败原因留到 reset，
    避免关闭过程中把错误悄悄抹掉。同一事件循环里可以再 init。
    """
    global _saver, _conn, _initialized

    if _conn is not None:
        try:
            await _conn.close()
        except Exception:
            logger.warning("checkpointer close failed", exc_info=True)

    _saver = None
    _conn = None
    _initialized = False
    logger.info("checkpointer closed")


async def load_checkpoint_tuple(key: str) -> Any | None:
    """按内部 key 读最新 checkpoint。关开关时返回 None；读失败抛 CheckpointUnavailable。"""
    saver = get_checkpointer()
    if saver is None:
        return None
    try:
        # aget_tuple：直接问 saver，拿到原始 checkpoint 元组（含 pending_writes）
        return await saver.aget_tuple({"configurable": {"thread_id": key}})
    except Exception as exc:
        raise CheckpointUnavailable("读取会话存档失败") from exc


async def delete_thread(key: str) -> None:
    """按内部 key 删一条 thread 的全部 checkpoint。

    调用方必须已经把 user_id 和公开 thread_id 合成 key。
    对话还在跑时不要删，图可能正在写同一条 thread。
    开关关闭时没有 saver，当作无事可做。
    """
    saver = get_checkpointer()
    if saver is None:
        return
    await saver.adelete_thread(key)


async def delete_user_thread(user_id: int, thread_id: str) -> None:
    """给本进程以外的调用方用的删除入口。

    user_id 必须来自 JWT，不能来自请求体。这里再派生内部 key，
    避免调用方拿着别人的公开 thread_id 去删别人的存档。
    L2.3 不把这个函数接到 HTTP。会话列表和删用户时清档留给后面的层。
    """
    await delete_thread(checkpoint_key_for(user_id, thread_id))


def reset_checkpointer_for_tests() -> None:
    """只给单测用。把模块状态拨回「还没 init」。

    不关闭连接。调用前要先 await close_checkpointer()，
    否则旧连接还挂在已经结束的事件循环上。生产代码不要调用。
    """
    global _saver, _conn, _initialized, _init_error
    _saver = None
    _conn = None
    _initialized = False
    _init_error = None
