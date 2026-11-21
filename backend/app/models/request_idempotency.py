from typing import Any

from sqlalchemy import JSON, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class RequestIdempotency(Base):
    """写请求幂等账本 去重表的相关内容。只记录“同一次确认”，不承载业务状态。"""

    __tablename__ = "request_idempotency"
    __table_args__ = (
        UniqueConstraint("user_id", "idempotency_key", name="uq_idem_user_key"),
        Index("idx_idem_create_time", "create_time"),
        {"comment": "写请求幂等记录"},
    )

    user_id: Mapped[int] = mapped_column(comment="请求用户，只从 JWT 取", nullable=False)
    idempotency_key: Mapped[str] = mapped_column(
        String(128), comment="客户端幂等键，统一小写", nullable=False
    )
    operation: Mapped[str] = mapped_column(
        String(32), comment="操作：create", nullable=False
    )
    request_hash: Mapped[str] = mapped_column(
        String(64), comment="规范化请求体的 SHA-256", nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(16),
        comment="processing/success/failed",
        nullable=False,
        default="processing",
    )
    response: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, comment="首次成功响应投影；failed 只记简短原因", nullable=True
    )
