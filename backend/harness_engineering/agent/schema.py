"""Agent 上下文与异常类型。"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel


class LabContext(BaseModel):
    user_id: int
    username: str
    name: str
    role: str


class Phase(str, Enum):
    planning = "planning"
    executing = "executing"
    reviewing = "reviewing"  # L0 不用，L2 再启用
    result = "result"


class AgentUnavailable(Exception):
    """Agent 无法创建、工具不可用或角色不允许。

    code 给 SSE；detail 只进日志和 trace。
    """

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(detail or code)
