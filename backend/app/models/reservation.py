from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.equipment import Equipment
from app.models.lab import Lab
from app.models.user import User


class Reservation(Base):
    __tablename__ = "reservations"
    __table_args__ = (
        Index("idx_reservation_scan", "status", "date", "start_time"),
        Index("idx_reservation_no_show", "user_id", "status", "no_show_voided", "date"),
        Index("idx_reservation_voided_by", "voided_by"),
        # 创建时按实验室锁重叠预约。最左列是 lab_id，不同实验室的间隙锁不会落在同一段上。
        Index("idx_reservation_lab_overlap", "lab_id", "date", "start_time"),
        {"comment": "预约信息"},
    )

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"), comment="预约人", nullable=False
    )
    lab_id: Mapped[int] = mapped_column(
        ForeignKey("labs.id"), comment="实验室", nullable=False
    )
    date: Mapped[str] = mapped_column(String(20), comment="预约日期", nullable=False)
    start_time: Mapped[str] = mapped_column(
        String(20), comment="开始时间", nullable=False
    )
    end_time: Mapped[str] = mapped_column(
        String(20), comment="结束时间", nullable=False
    )
    purpose: Mapped[str] = mapped_column(
        String(20),
        comment="用途：class-上课，graduation-毕业设计，research-科研实验，personal-个人练习",
        nullable=False,
    )
    people_count: Mapped[int] = mapped_column(
        Integer, comment="人数", nullable=False, default=1
    )
    course: Mapped[str | None] = mapped_column(
        String(100), comment="课程或课题，个人练习可为空", nullable=True
    )
    remark: Mapped[str | None] = mapped_column(
        String(255), comment="备注", nullable=True
    )
    reason: Mapped[str | None] = mapped_column(
        String(255), comment="审核拒绝原因（后续取消原因复用）", nullable=True
    )
    cancel_source: Mapped[str | None] = mapped_column(
        String(20),
        comment="取消来源：student-学生主动取消，closure-系统闭馆取消",
        nullable=True,
    )
    status: Mapped[int] = mapped_column(
        comment="预约状态 0待审核，1已通过，2已拒绝，3已取消，4已过期，5使用中，6已完成，7爽约",
        nullable=False,
        default=0,
    )
    check_in_time: Mapped[datetime | None] = mapped_column(
        DateTime,
        comment="签到时间",
        nullable=True,
    )
    check_out_time: Mapped[datetime | None] = mapped_column(
        DateTime,
        comment="签退时间",
        nullable=True,
    )
    usage_note: Mapped[str | None] = mapped_column(
        String(255),
        comment="使用备注/自动收口说明",
        nullable=True,
    )
    auto_closed: Mapped[int] = mapped_column(
        Integer,
        comment="是否超时自动收口：0-否，1-是",
        nullable=False,
        default=0,
    )
    no_show_voided: Mapped[int] = mapped_column(
        Integer,
        comment="爽约是否已核销：0-否，1-是",
        nullable=False,
        default=0,
    )
    void_reason: Mapped[str | None] = mapped_column(
        String(255), comment="爽约核销原因", nullable=True
    )
    voided_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"), comment="核销人", nullable=True
    )
    voided_at: Mapped[datetime | None] = mapped_column(
        DateTime, comment="核销时间", nullable=True
    )

    user: Mapped[User] = relationship(foreign_keys=[user_id])
    lab: Mapped[Lab] = relationship()
    voided_by_user: Mapped[User | None] = relationship(foreign_keys=[voided_by])
    items: Mapped[list["ReservationItem"]] = relationship(
        back_populates="reservation", cascade="all, delete-orphan"
    )


class ReservationItem(Base):
    __tablename__ = "reservation_items"
    __table_args__ = (
        UniqueConstraint(
            "reservation_id", "equipment_id", name="uk_reservation_equipment"
        ),
        {"comment": "预约设备明细"},
    )

    reservation_id: Mapped[int] = mapped_column(
        ForeignKey("reservations.id"), comment="所属预约", nullable=False
    )
    equipment_id: Mapped[int] = mapped_column(
        ForeignKey("equipments.id"), comment="设备", nullable=False
    )
    quantity: Mapped[int] = mapped_column(
        Integer, comment="使用数量", nullable=False, default=1
    )

    reservation: Mapped[Reservation] = relationship(back_populates="items")
    equipment: Mapped[Equipment] = relationship()
