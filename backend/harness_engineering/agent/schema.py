"""Agent 上下文与异常类型。"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, field_validator

from app.utils.datetime_utils import parse_date

# ISO 星期：1=周一 … 7=周日。由 today 派生，不从外部传入。
_WEEKDAY_TEXT = {
    1: "周一",
    2: "周二",
    3: "周三",
    4: "周四",
    5: "周五",
    6: "周六",
    7: "周日",
}


class LabContext(BaseModel):
    user_id: int
    username: str
    name: str
    role: str
    # 服务器本地日期，YYYY-MM-DD。由 app/api/ai.py 每个请求注入一次。
    # 必填、不给默认值：漏传会立刻失败，避免提示词里的「今天」是空的或偷偷取了另一次系统时间。
    today: str

    @field_validator("today")
    @classmethod
    def _validate_today(cls, value: str) -> str:
        try:
            parse_date(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("today 必须是 YYYY-MM-DD") from exc
        return value

    @property
    def weekday(self) -> int:
        """ISO 星期：1=周一，7=周日。"""
        return parse_date(self.today).isoweekday()

    @property
    def weekday_text(self) -> str:
        return _WEEKDAY_TEXT[self.weekday]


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
