from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    messages: list[ChatMessage] = Field(min_length=1, max_length=40)  #messages 必须是 ChatMessage 列表，至少 1 条、最多 40 条——不对就拒。
    # 公开会话 id。会参与服务端内部 key，所以限制字符集；不带则由服务端生成。
    thread_id: str | None = Field(
        default=None,
        max_length=64,
        pattern=r"^[A-Za-z0-9_-]{1,64}$",
    )

    @field_validator("messages")  #校验钩子
    @classmethod
    def _last_must_be_user(cls, value: list[ChatMessage]) -> list[ChatMessage]:
        if value[-1].role != "user":
            raise ValueError("最后一条消息必须是用户消息")
        return value
