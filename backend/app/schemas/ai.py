"""AI 聊天相关的请求/响应模型。

L2.5 在原有 ChatMessage / ChatRequest 上补了两块：
- ResumeDecision：用户对一次暂停的决定（approve / reject；edit 只过校验、不执行）
- ThreadStateResponse：/state 返回「这条会话还停不停着」

校验只保证形状合法。真正能不能恢复、过没过期，由 ai.py / stream_adapter 决定。
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ChatMessage(BaseModel):
    """一轮对话里的一条消息。只允许 user / assistant，禁止多余字段。"""

    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class ResumeDecision(BaseModel):
    """恢复一次暂停的请求体。

    type：
    - approve：按原参数继续执行写工具
    - reject：取消本次写入；可带 message 说明原因
    - edit：模型层允许出现，但接口/适配器会回 DECISION_NOT_ALLOWED
      （改参应走「拒绝 + 重新说需求 + 第二次中断」）
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["approve", "reject", "edit"]
    message: str | None = Field(default=None, max_length=200)
    args: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _check(self) -> "ResumeDecision":
        # edit 必须带新参数；approve/reject 不能带 args，避免半改半跑。
        if self.type == "edit":
            if not self.args:
                raise ValueError("edit 必须带 args")
        elif self.args is not None:
            raise ValueError("只有 edit 可以带 args")
        # 批准就是按原样继续，不需要附言。
        if self.type == "approve" and self.message:
            raise ValueError("approve 不能带 message")
        return self


class ChatRequest(BaseModel):
    """POST /chat/stream 的请求体。

    两条互斥路径：
    1. 普通聊天：messages 非空，最后一条必须是 user；resume 为空
    2. 恢复暂停：resume 非空；messages 必须空；thread_id 必填
       （没有会话号就找不到那次暂停）
    """

    model_config = ConfigDict(extra="forbid")

    # 普通聊天用。恢复路径下保持空列表，不再要求至少 1 条。
    messages: list[ChatMessage] = Field(default_factory=list, max_length=40)
    # 公开会话号。会拼进内部 key（用户id:thread_id），所以限制字符集。
    # 普通聊天可不带，由服务端签发；恢复路径必须带。
    thread_id: str | None = Field(
        default=None,
        max_length=64,
        pattern=r"^[A-Za-z0-9_-]{1,64}$",
    )
    resume: ResumeDecision | None = None
    # L3 新前端显式声明；L3.5 起用于写路径门禁。旧前端不带仍然合法。
    # 本层（L3.1）只让字段过校验，不做门禁读取。
    client: Literal["l3"] | None = None

    @model_validator(mode="after")
    def _check(self) -> "ChatRequest":
        if self.resume is None:
            if not self.messages:
                raise ValueError("messages 不能为空")
            if self.messages[-1].role != "user":
                raise ValueError("最后一条消息必须是用户消息")
            return self
        # 恢复时不要再夹带新消息，避免「一边批准一边改需求」。
        if self.messages:
            raise ValueError("resume 与 messages 不能同时提交")
        if not self.thread_id:
            raise ValueError("resume 必须带 thread_id")
        return self


class ThreadStateResponse(BaseModel):
    """GET /chat/{thread_id}/state 的 data 载荷。

    - interrupted=false：没有待确认，可继续普通聊天
    - interrupted=true：还停着，前端可凭 summary / allowed_decisions 画确认框
    - interrupted=false 且 expired=true：曾经停过，但已过期或跨天，不能再批准
    """

    thread_id: str
    interrupted: bool
    expired: bool = False
    interrupt_type: str | None = None
    summary: str = ""
    # 对外只暴露 approve/reject，和协议一致。
    allowed_decisions: list[Literal["approve", "reject"]] = Field(default_factory=list)
    expires_at: str | None = None
