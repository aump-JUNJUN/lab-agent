"""unique username, lab name, and equipment name within a lab

Revision ID: c4e8a1b92d10
Revises: 6ba437437a7c
Create Date: 2026-11-12 16:40:00.000000

"""
from typing import Sequence, Union

from alembic import op


revision: str = "c4e8a1b92d10"
down_revision: Union[str, Sequence[str], None] = "6ba437437a7c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index("uq_users_username", "users", ["username"], unique=True)
    op.create_index("uq_labs_name", "labs", ["name"], unique=True)
    op.create_index(
        "uq_equipment_lab_name", "equipments", ["lab_id", "name"], unique=True
    )


def downgrade() -> None:
    op.drop_index("uq_equipment_lab_name", table_name="equipments")
    op.drop_index("uq_labs_name", table_name="labs")
    op.drop_index("uq_users_username", table_name="users")
