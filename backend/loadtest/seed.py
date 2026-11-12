"""给 lab_agent_test 准备压测基线数据。

只读环境变量 TEST_DATABASE_URL。库名必须正好是 lab_agent_test，
否则直接退出。会清空这个库里的业务表，再写入容量放大的实验室、
账号，以及签到/签退要用的预约。不读 backend/.env，也不连开发库。

在 backend 目录执行：python -m loadtest.seed
"""

import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.common.enums import ReservationStatus
from app.models.lab import Lab
from app.models.lab_schedule import LabOpenSchedule
from app.models.reservation import Reservation
from app.models.user import User
from app.utils.password import hash_password

STUDENT_COUNT = 100
LAB_COUNT = 4
LAB_CAPACITY = 200
PASSWORD = "loadtest123"
FIXTURES = Path(__file__).with_name("fixtures.json")

# 子表在前，避免外键拦住删除。只清业务表，保留 alembic_version。
BUSINESS_TABLES = (
    "reservation_items",
    "reservations",
    "training_records",
    "equipments",
    "lab_closures",
    "lab_open_schedules",
    "labs",
    "users",
)


def _database_name(url: str) -> str:
    return urlparse(url).path.lstrip("/").split("?")[0]


def _windows(now: datetime) -> tuple[datetime, datetime, datetime, datetime]:
    """签到、签退各一段，都在今天，而且互不重叠。离零点太近就停下，避免叠到一起。"""
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = midnight + timedelta(hours=23, minutes=50)
    checkin_start = max(now - timedelta(minutes=2), midnight)
    checkin_end = checkin_start + timedelta(minutes=30)
    checkout_start = checkin_end + timedelta(minutes=10)
    checkout_end = checkout_start + timedelta(minutes=30)
    if checkout_end > day_end or checkin_end <= checkin_start:
        sys.exit("现在离零点太近，签到和签退排不到同一天里互不重叠的时段。请明天白天再跑。")
    return checkin_start, checkin_end, checkout_start, checkout_end


def _create_base(now: datetime) -> datetime:
    """创建预约从三小时后开始，避开上面两条已占用的时段。贴近日末就改到明天上午。"""
    start = (now + timedelta(hours=3)).replace(second=0, microsecond=0)
    end = start + timedelta(minutes=30)
    if start.date() != end.date():
        tomorrow = now.date() + timedelta(days=1)
        start = datetime.combine(tomorrow, datetime.min.time()).replace(hour=9)
    return start


def _clock(value: datetime) -> tuple[str, str]:
    return value.strftime("%Y-%m-%d"), value.strftime("%H:%M")


def main() -> None:
    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        sys.exit("请先设置 TEST_DATABASE_URL，指向 lab_agent_test。")
    name = _database_name(url)
    if name != "lab_agent_test":
        sys.exit(f"拒绝执行：库名是 {name!r}，只允许 lab_agent_test。")

    engine = create_engine(url, pool_pre_ping=True)
    session = sessionmaker(bind=engine, autoflush=False)()
    now = datetime.now().replace(second=0, microsecond=0)
    try:
        for table in BUSINESS_TABLES:
            session.execute(text(f"DELETE FROM {table}"))
        session.commit()

        password_hash = hash_password(PASSWORD)
        admin = User(
            username="load-admin",
            password=password_hash,
            name="压测管理员",
            role="admin",
            status=1,
        )
        session.add(admin)
        students = []
        for index in range(1, STUDENT_COUNT + 1):
            student = User(
                username=f"load-{index:03d}",
                password=password_hash,
                name=f"压测学生{index:03d}",
                role="student",
                status=1,
            )
            students.append(student)
        session.add_all(students)

        labs = []
        for index in range(1, LAB_COUNT + 1):
            lab = Lab(
                name=f"压测实验室{index}",
                location=f"压测楼{index}层",
                capacity=LAB_CAPACITY,
                open_time="00:00",
                close_time="23:59",
                status=1,
                description="压测基线数据，容量放大，用来看接口速度",
            )
            labs.append(lab)
        session.add_all(labs)
        session.flush()

        for lab in labs:
            for weekday in range(1, 8):
                session.add(
                    LabOpenSchedule(
                        lab_id=lab.id,
                        weekday=weekday,
                        is_open=1,
                        open_time="00:00",
                        close_time="23:59",
                    )
                )

        checkin_start, checkin_end, checkout_start, checkout_end = _windows(now)
        checkin_date, checkin_start_text = _clock(checkin_start)
        _, checkin_end_text = _clock(checkin_end)
        checkout_date, checkout_start_text = _clock(checkout_start)
        _, checkout_end_text = _clock(checkout_end)
        deadline = min(checkin_start + timedelta(minutes=15), checkin_end)

        student_rows = []
        for index, student in enumerate(students):
            lab = labs[index % len(labs)]
            check_in = Reservation(
                user_id=student.id,
                lab_id=lab.id,
                date=checkin_date,
                start_time=checkin_start_text,
                end_time=checkin_end_text,
                purpose="personal",
                people_count=1,
                status=ReservationStatus.APPROVED,
            )
            check_out = Reservation(
                user_id=student.id,
                lab_id=lab.id,
                date=checkout_date,
                start_time=checkout_start_text,
                end_time=checkout_end_text,
                purpose="personal",
                people_count=1,
                status=ReservationStatus.IN_USE,
            )
            session.add(check_in)
            session.add(check_out)
            student_rows.append((student, check_in, check_out))
        session.commit()

        create_base = _create_base(now)
        payload = {
            "password": PASSWORD,
            "admin": {"username": admin.username},
            "students": [
                {
                    "username": student.username,
                    "check_in_id": check_in.id,
                    "check_out_id": check_out.id,
                }
                for student, check_in, check_out in student_rows
            ],
            "lab_ids": [lab.id for lab in labs],
            "create_base": create_base.isoformat(timespec="minutes"),
            "check_in_until": deadline.strftime("%H:%M"),
        }
        FIXTURES.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    finally:
        session.close()
        engine.dispose()

    print(
        f"已写入 lab_agent_test：实验室 {LAB_COUNT} 间（容量 {LAB_CAPACITY}），"
        f"学生 {STUDENT_COUNT} 个，管理员 load-admin。"
    )
    print(f"签到大约在 {deadline.strftime('%H:%M')} 前有效，过点再跑请重新执行本脚本。")
    print(f"新建预约从 {create_base.strftime('%Y-%m-%d %H:%M')} 往后排，避开已占用时段。")
    print(f"账号清单：{FIXTURES}")


if __name__ == "__main__":
    main()
