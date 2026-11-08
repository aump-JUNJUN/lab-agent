from sqlalchemy import ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.equipment import Equipment
from app.models.user import User


class TrainingRecord(Base):
    __tablename__ = "training_records"
    __table_args__ = (
        Index("idx_training_user_equipment", "user_id", "equipment_id", "expires_at"),
        Index("idx_training_equipment", "equipment_id"),
        {"comment": "设备安全培训记录"},
    )

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"), comment="被培训人", nullable=False
    )
    equipment_id: Mapped[int] = mapped_column(
        ForeignKey("equipments.id"), comment="设备", nullable=False
    )
    passed_at: Mapped[str] = mapped_column(
        String(20), comment="通过日期 YYYY-MM-DD", nullable=False
    )
    expires_at: Mapped[str] = mapped_column(
        String(20), comment="失效日期 YYYY-MM-DD", nullable=False
    )
    remark: Mapped[str | None] = mapped_column(
        String(255), comment="备注", nullable=True
    )
    created_by: Mapped[int] = mapped_column(
        ForeignKey("users.id"), comment="登记人", nullable=False
    )

    user: Mapped[User] = relationship(foreign_keys=[user_id])
    creator: Mapped[User] = relationship(foreign_keys=[created_by])
    equipment: Mapped[Equipment] = relationship()
