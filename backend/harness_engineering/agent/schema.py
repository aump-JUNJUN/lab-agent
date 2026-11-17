"""Agent 上下文与异常类型。"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel


class LabContext(BaseModel):
    user_id: int
    username: str
    name: str
    role: str


    planning = "planning"
class Phase(str, Enum):
    executing = "executing"
    reviewing = "reviewing"  # L0 不用，L2 再启用
    result = "result"


class AgentUnavailable(Exception):
    """Agent 无法创建、工具不可用或角色不允许。"""
