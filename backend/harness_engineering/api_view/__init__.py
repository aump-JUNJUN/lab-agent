"""HTTP ↔ Agent 接入层：缓存与 SSE 事件适配。"""

from __future__ import annotations

from harness_engineering.api_view.agent_loader import AgentLoader

_agent_loader: AgentLoader | None = None  #全局命名，没有的话再放进去


def get_agent_loader() -> AgentLoader:
    """懒创建默认 loader，避免 import 时立刻拉起 deepagents。"""
    global _agent_loader   # 修改全局作用域中的变量_agent_loader

    if _agent_loader is None:

        from harness_engineering.agent.main_agent import create_main_agent  #延迟导入

        _agent_loader = AgentLoader(builder=create_main_agent)

    return _agent_loader



# 兼容文档中的 agent_loader 名称（属性访问时再构建）
class _LoaderProxy:
    def __getattr__(self, name: str):
        return getattr(get_agent_loader(), name)


agent_loader = _LoaderProxy()

__all__ = ["AgentLoader", "agent_loader", "get_agent_loader"]
