"""add request idempotency ledger

Revision ID: b7e4d2a91c05
Revises: e5a91c4d7b20
Create Date: 2026-11-21 12:55:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "b7e4d2a91c05"
down_revision: Union[str, Sequence[str], None] = "e5a91c4d7b20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "request_idempotency",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False, comment="主键ID"),
        sa.Column("user_id", sa.Integer(), nullable=False, comment="请求用户"),
        sa.Column(
            "idempotency_key",
            sa.String(length=128),
            nullable=False,
            comment="客户端幂等键，统一小写",
        ),
        sa.Column("operation", sa.String(length=32), nullable=False, comment="操作：create"),
        sa.Column(
            "request_hash",
            sa.String(length=64),
            nullable=False,
            comment="规范化请求体的 SHA-256",
        ),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            comment="processing/success/failed",
        ),
        sa.Column(
            "response",
            sa.JSON(),
            nullable=True,
            comment="首次成功响应投影；failed 只记简短原因",
        ),
        sa.Column("create_time", sa.DateTime(), nullable=False, comment="创建时间"),
        sa.Column("update_time", sa.DateTime(), nullable=False, comment="更新时间"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_idem_user_key"),
        comment="写请求幂等记录",
    )
    op.create_index(
        "idx_idem_create_time",
        "request_idempotency",
        ["create_time"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_idem_create_time", table_name="request_idempotency")
    op.drop_table("request_idempotency")
