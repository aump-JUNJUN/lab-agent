from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.models.lab import Lab
from app.models.user import User


class LabOpenSchedule(Base):
    __tablename__ = "lab_open_schedules"
    __table_args__ = (
        UniqueConstraint("lab_id", "weekday", name="uk_lab_weekday"),
        {"comment": "实验室一周开放作息"},
    )

    """
    lab_open_schedules 只连实验室。一间实验室有 7 行作息，一行是一个星期。外码是 lab_id，指向 labs.id。模型里的 lab 是从一行作息找回那间实验室

    """
    lab_id: Mapped[int] = mapped_column(ForeignKey("labs.id"), comment="实验室", nullable=False)
    weekday: Mapped[int] = mapped_column(Integer, comment="星期 1~7", nullable=False)
    is_open: Mapped[int] = mapped_column(Integer, comment="是否开放", nullable=False, default=1)
    open_time: Mapped[str | None] = mapped_column(String(20), comment="开放开始时间", nullable=True)
    close_time: Mapped[str | None] = mapped_column(String(20), comment="开放结束时间", nullable=True)

    lab: Mapped[Lab] = relationship()


class LabClosure(Base):
    __tablename__ = "lab_closures"
    __table_args__ = (
        UniqueConstraint("lab_id", "date", name="uk_lab_date"),
        {"comment": "实验室临时闭馆"},
    )
    """
    lab_closures 连两头。一间实验室可以有很多天闭馆，外码 lab_id 指向 labs.id。一个管理员也可以登记很多条闭馆，外码 created_by 指向 users.id。lab 和 creator 分别从一条闭馆记录找回实验室和登记人。
    """
    lab_id: Mapped[int] = mapped_column(ForeignKey("labs.id"), comment="实验室", nullable=False)
    date: Mapped[str] = mapped_column(String(20), comment="闭馆日期", nullable=False)
    reason: Mapped[str] = mapped_column(String(255), comment="闭馆原因", nullable=False)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"), comment="登记人", nullable=False)

    """
    relationship() 是给 Python 用的：拿到一条闭馆记录后，可以直接走到它对应的那一整行。
    SQLAlchemy 会根据 lab_id 自动帮你查出对应的 Lab 对象，LabClosure.lab 拿到的是一个完整的 Lab 对象：
    """
    
    lab: Mapped[Lab] = relationship()
    creator: Mapped[User] = relationship()
