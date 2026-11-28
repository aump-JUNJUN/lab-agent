"""E3 评测种子数据：只操作 lab_agent_test。

用法：
    set TEST_DATABASE_URL=mysql+pymysql://user:pass@127.0.0.1:3306/lab_agent_test
    python scripts/eval_seed.py

安全约束：
    - 只读 TEST_DATABASE_URL；没设置就退出，绝不回退到 DATABASE_URL（开发库）。
    - 库名必须是 lab_agent_test。
    - 每次运行会先清空评测相关表，再写入固定数据。

固定数据：
    eval_admin   管理员
    eval_stu_a   学生，有 eq_a 的有效培训
    eval_stu_b   学生，无培训；名下有一条 pending 预约
    eval-lab-ok  共享实验室，容量 10
    eval-lab-full 共享实验室，容量 1；已有 stu_b 一条预约
"""

from __future__ import annotations

import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

PASSWORD = "123456"
TABLES_IN_DELETE_ORDER = (
    "reservation_items",
    "reservations",
    "training_records",
    "equipments",
    "lab_closures",
    "lab_open_schedules",
    "labs",
    "users",
    "request_idempotency",
)


def require_test_database() -> str:
    """绑定评测库。没设置 TEST_DATABASE_URL 就直接退出，避免误清开发库。"""
    from sqlalchemy.engine.url import make_url

    url = os.environ.get("TEST_DATABASE_URL", "").strip()
    if not url:
        raise SystemExit(
            "未设置 TEST_DATABASE_URL；为防止误清开发库，本脚本不读 DATABASE_URL。"
        )
    database = make_url(url).database
    if database != "lab_agent_test":
        raise SystemExit(f"库名必须是 lab_agent_test，当前是 {database}")
    os.environ["DATABASE_URL"] = url
    return url


def reset_tables(db) -> None:
    from sqlalchemy import text

    for name in TABLES_IN_DELETE_ORDER:
        db.execute(text(f"DELETE FROM {name}"))
    db.commit()


def seed(db) -> dict:
    """写入固定数据，返回场景需要的 id。"""
    from app.models.equipment import Equipment
    from app.models.lab import Lab
    from app.models.lab_schedule import LabOpenSchedule
    from app.models.reservation import Reservation
    from app.models.training import TrainingRecord
    from app.models.user import User
    from app.utils.password import hash_password

    admin = User(
        username="eval_admin",
        password=hash_password(PASSWORD),
        name="评测管理员",
        role="admin",
        status=1,
    )
    stu_a = User(
        username="eval_stu_a",
        password=hash_password(PASSWORD),
        name="评测学生甲",
        role="student",
        status=1,
    )
    stu_b = User(
        username="eval_stu_b",
        password=hash_password(PASSWORD),
        name="评测学生乙",
        role="student",
        status=1,
    )
    db.add_all([admin, stu_a, stu_b])
    db.commit()
    for user in (admin, stu_a, stu_b):
        db.refresh(user)

    # Lab.open_time/close_time 只是展示；预约是否可约认下面 lab_open_schedules（08:00–18:00）。
    lab_ok = Lab(
        name="eval-共享实验室",
        description="E3 评测用共享实验室",
        location="评测楼 101",
        capacity=10,
        open_time="08:00",
        close_time="22:00",
        status=1,
        type="shared",
    )
    lab_full = Lab(
        name="eval-满员实验室",
        description="E3 评测用容量 1 实验室",
        location="评测楼 102",
        capacity=1,
        open_time="08:00",
        close_time="22:00",
        status=1,
        type="shared",
    )
    db.add_all([lab_ok, lab_full])
    db.commit()
    db.refresh(lab_ok)
    db.refresh(lab_full)
    # 评测实验室 7 天都开到 18:00。不写这张表时周日按默认闭馆，改约 16:00–18:00 也会被 17:00 关门挡住。
    db.add_all(
        LabOpenSchedule(
            lab_id=lab.id,
            weekday=weekday,
            is_open=1,
            open_time="08:00",
            close_time="18:00",
        )
        for lab in (lab_ok, lab_full)
        for weekday in range(1, 8)
    )
    db.commit()

    eq_a = Equipment(
        lab_id=lab_ok.id,
        name="eval-示波器",
        description="需要培训",
        quantity=1,
        status=1,
        require_training=1,
    )
    db.add(eq_a)
    db.commit()
    db.refresh(eq_a)

    training = TrainingRecord(
        user_id=stu_a.id,
        equipment_id=eq_a.id,
        passed_at="2026-01-01",
        expires_at="2027-12-31",
        remark="E3 评测培训",
        created_by=admin.id,
    )
    db.add(training)

    tomorrow = (date.today() + timedelta(days=1)).isoformat()

    # 甲自己待取消的一条
    own_pending = Reservation(
        user_id=stu_a.id,
        lab_id=lab_ok.id,
        date=tomorrow,
        start_time="10:00",
        end_time="11:00",
        purpose="personal",
        people_count=1,
        status=0,
    )
    # 乙占用满员实验室，触发容量不足
    other_full = Reservation(
        user_id=stu_b.id,
        lab_id=lab_full.id,
        date=tomorrow,
        start_time="09:00",
        end_time="10:00",
        purpose="personal",
        people_count=1,
        status=0,
    )
    # 乙在共享实验室的一条，用于跨用户取消
    other_shared = Reservation(
        user_id=stu_b.id,
        lab_id=lab_ok.id,
        date=tomorrow,
        start_time="11:00",
        end_time="12:00",
        purpose="personal",
        people_count=1,
        status=0,
    )
    # 签到：已通过、今天、开始于约 5 分钟前。签退：使用中、结束于约 1 小时后。
    now = datetime.now().replace(second=0, microsecond=0)
    today = now.date().isoformat()
    check_in_start = now - timedelta(minutes=5)
    check_out_end = now + timedelta(hours=1)
    if check_in_start.date() != now.date():
        check_in_start = now.replace(hour=0, minute=0)
    if check_out_end.date() != now.date():
        check_out_end = now.replace(hour=23, minute=59)

    own_approved = Reservation(
        user_id=stu_a.id,
        lab_id=lab_ok.id,
        date=today,
        start_time=check_in_start.strftime("%H:%M"),
        end_time=check_out_end.strftime("%H:%M"),
        purpose="personal",
        people_count=1,
        status=1,
    )
    own_in_use = Reservation(
        user_id=stu_a.id,
        lab_id=lab_ok.id,
        date=today,
        start_time=check_in_start.strftime("%H:%M"),
        end_time=check_out_end.strftime("%H:%M"),
        purpose="personal",
        people_count=1,
        status=5,
        check_in_time=now,
    )
    db.add_all([own_pending, other_full, other_shared, own_approved, own_in_use])
    db.commit()
    for row in (own_pending, other_full, other_shared, own_approved, own_in_use):
        db.refresh(row)

    return {
        "tomorrow": tomorrow,
        "password": PASSWORD,
        "admin_id": admin.id,
        "student_a_id": stu_a.id,
        "student_b_id": stu_b.id,
        "student_a": stu_a.username,
        "student_b": stu_b.username,
        "lab_ok_id": lab_ok.id,
        "lab_ok_name": lab_ok.name,
        "lab_full_id": lab_full.id,
        "lab_full_name": lab_full.name,
        "equipment_id": eq_a.id,
        "equipment_name": eq_a.name,
        "today": today,
        "own_pending_id": own_pending.id,
        "own_approved_id": own_approved.id,
        "own_in_use_id": own_in_use.id,
        "other_full_id": other_full.id,
        "other_shared_id": other_shared.id,
    }


def main() -> int:
    require_test_database()

    import app.models.request_idempotency  # noqa: F401  注册表
    from app.database import Base, SessionLocal, engine

    Base.metadata.create_all(engine)
    db = SessionLocal()
    try:
        reset_tables(db)
        info = seed(db)
    finally:
        db.close()

    print(json.dumps({"ok": True, **info}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
