"""index reservations by lab, date, and start time for overlap locks

Revision ID: e5a91c4d7b20
Revises: c4e8a1b92d10
Create Date: 2026-11-13 10:56:00.000000

"""
from typing import Sequence, Union

from alembic import op


revision: str = "e5a91c4d7b20"
down_revision: Union[str, Sequence[str], None] = "c4e8a1b92d10"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "idx_reservation_lab_overlap",
        "reservations",
        ["lab_id", "date", "start_time"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_reservation_lab_overlap", table_name="reservations")
