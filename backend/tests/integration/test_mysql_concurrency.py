"""InnoDB 上的并发用例。每个参与者自己的连接，不用 monkeypatch 模拟竞争。"""

import logging
import threading
from contextlib import contextmanager
from datetime import datetime

import pytest
from sqlalchemy import text

import app.database as database
from app.common.enums import (
    OCCUPYING_STATUSES,
    LabType,
    Purpose,
    ReservationStatus,
)
from app.common.exceptions import BusinessException
from app.models.equipment import Equipment
from app.models.lab import Lab
from app.models.reservation import Reservation, ReservationItem
from app.models.user import User
from app.schemas.auth import RegisterRequest
from app.schemas.equipment import EquipmentCreateRequest
from app.schemas.lab import LabCreateRequest
from app.schemas.reservation import (
    ReservationCreateRequest,
    ReservationItemCreateRequest,
)
from app.services import auth_service, equipment_service, lab_service, no_show_service
from app.services import reservation_service

pytestmark = pytest.mark.integration

logger = logging.getLogger(__name__)

DAY = datetime(2026, 6, 1, 9, 0, 0)
CLOCKS: dict[int, datetime] = {}


@pytest.fixture
def clock(monkeypatch):
    import app.utils.datetime_utils as datetime_utils

    real = datetime

    class FrozenDateTime(real):
        @classmethod
        def now(cls, tz=None):
            return CLOCKS.get(threading.get_ident(), DAY)

    monkeypatch.setattr(datetime_utils, "datetime", FrozenDateTime)
    CLOCKS.clear()
    CLOCKS[threading.get_ident()] = DAY
    return CLOCKS


def _run(workers: list):
    barrier = threading.Barrier(len(workers))
    results = [None] * len(workers)

    def run_one(index, worker):
        try:
            results[index] = ("ok", worker(barrier))
        except BusinessException as exc:
            results[index] = ("biz", exc.message)
        except Exception as exc:
            results[index] = ("err", f"{type(exc).__name__}: {exc}")

    threads = [
        threading.Thread(target=run_one, args=(index, worker))
        for index, worker in enumerate(workers)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    errors = [item for item in results if item[0] == "err"]
    assert not errors, errors
    return results


def _one_winner(results, loser_message: str):
    ok = [item for item in results if item[0] == "ok"]
    biz = [item for item in results if item[0] == "biz"]
    assert len(ok) == 1, results
    assert len(biz) == 1, results
    assert loser_message in biz[0][1]
    return ok[0], biz[0]


def _add_user(db, username, role="student"):
    user = User(
        username=username,
        password="unused",
        name=username,
        role=role,
        status=1,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _add_lab(db, name, capacity, lab_type="shared"):
    lab = Lab(
        name=name,
        capacity=capacity,
        open_time="08:00",
        close_time="17:00",
        status=1,
        type=lab_type,
    )
    db.add(lab)
    db.commit()
    db.refresh(lab)
    return lab


def _request(lab_id, start="10:00", end="11:00", people=1, items=None):
    return ReservationCreateRequest(
        lab_id=lab_id,
        date="2026-06-01",
        start_time=start,
        end_time=end,
        purpose=Purpose.PERSONAL,
        people_count=people,
        items=items or [],
    )


def _create(user_id, data, moment=None):
    def worker(barrier):
        if moment is not None:
            CLOCKS[threading.get_ident()] = moment
        db = database.SessionLocal()
        try:
            barrier.wait(timeout=10)
            user = db.query(User).filter(User.id == user_id).one()
            reservation_service.create_reservation(db, user, data)
        finally:
            db.close()

    return worker


def _service(fn, moment=None):
    def worker(barrier):
        if moment is not None:
            CLOCKS[threading.get_ident()] = moment
        barrier.wait(timeout=10)
        return fn()

    return worker


def _occupying(db, lab_id=None, user_id=None):
    query = db.query(Reservation).filter(Reservation.status.in_(OCCUPYING_STATUSES))
    if lab_id is not None:
        query = query.filter(Reservation.lab_id == lab_id)
    if user_id is not None:
        query = query.filter(Reservation.user_id == user_id)
    return query.all()


@contextmanager
def _fresh():
    session = database.SessionLocal()
    try:
        yield session
    finally:
        session.close()


def _wipe():
    with database.engine.begin() as conn:
        for name in (
            "reservation_items",
            "reservations",
            "training_records",
            "equipments",
            "lab_closures",
            "lab_open_schedules",
            "labs",
            "users",
        ):
            conn.execute(text(f"DELETE FROM {name}"))


def test_shared_lab_last_seat(db, clock):
    """共享实验室只剩 1 个座位时，两个连接只有一个能创建。"""
    lab = _add_lab(db, "共享-最后一座", 1)
    first = _add_user(db, "seat-a")
    second = _add_user(db, "seat-b")
    data = _request(lab.id)
    _one_winner(
        _run([_create(first.id, data), _create(second.id, data)]),
        "剩余座位不足",
    )
    with _fresh() as fresh:
        saved = _occupying(fresh)
        assert len(saved) == 1
        assert sum(row.people_count for row in saved) <= lab.capacity


def test_exclusive_lab_one_reservation(db, clock):
    """独占实验室同一时段只能有一条占用中的预约。"""
    lab = _add_lab(db, "独占-同时段", 20, "exclusive")
    first = _add_user(db, "ex-a")
    second = _add_user(db, "ex-b")
    data = _request(lab.id)
    _one_winner(
        _run([_create(first.id, data), _create(second.id, data)]),
        "该实验室为独占实验室，该时段已有申请",
    )
    with _fresh() as fresh:
        assert len(_occupying(fresh, lab_id=lab.id)) == 1


def test_same_user_same_slot(db, clock):
    """同一个人连点同一时段，只有一条预约能留下。"""
    lab = _add_lab(db, "本人时段", 20)
    user = _add_user(db, "double-click")
    data = _request(lab.id)
    _one_winner(
        _run([_create(user.id, data), _create(user.id, data)]),
        "该时段你已有其他申请",
    )
    with _fresh() as fresh:
        assert len(_occupying(fresh, user_id=user.id)) == 1


def test_equipment_last_unit(db, clock):
    """设备只剩 1 台时，两个申请不能都成功。"""
    lab = _add_lab(db, "设备台数", 20)
    equipment = Equipment(lab_id=lab.id, name="最后一台", quantity=1, status=1)
    db.add(equipment)
    db.commit()
    db.refresh(equipment)
    first = _add_user(db, "eq-a")
    second = _add_user(db, "eq-b")
    data = _request(
        lab.id,
        items=[ReservationItemCreateRequest(equipment_id=equipment.id, quantity=1)],
    )
    _one_winner(
        _run([_create(first.id, data), _create(second.id, data)]),
        "剩余数量不足",
    )
    with _fresh() as fresh:
        rows = (
            fresh.query(ReservationItem)
            .filter(ReservationItem.equipment_id == equipment.id)
            .all()
        )
        assert sum(row.quantity for row in rows) <= 1


def test_no_show_scan_blocks_create_after_limit(db, clock):
    """扫描与创建抢同一用户行。扫描先提交到 2 次时，创建不能再插入。"""
    refused = 0
    allowed = 0
    for _ in range(12):
        _wipe()
        db.expunge_all()
        lab = _add_lab(db, "爽约上限", 20)
        user = _add_user(db, "noshow-user")
        db.add(
            Reservation(
                user_id=user.id,
                lab_id=lab.id,
                date="2026-05-01",
                start_time="10:00",
                end_time="11:00",
                purpose="personal",
                people_count=1,
                status=ReservationStatus.NO_SHOW,
                no_show_voided=0,
            )
        )
        approved = Reservation(
            user_id=user.id,
            lab_id=lab.id,
            date="2026-06-01",
            start_time="08:00",
            end_time="09:00",
            purpose="personal",
            people_count=1,
            status=ReservationStatus.APPROVED,
        )
        db.add(approved)
        db.commit()
        moment = datetime(2026, 6, 1, 12, 0, 0)
        data = _request(lab.id, start="14:00", end="15:00")
        results = _run(
            [
                _create(user.id, data, moment),
                _service(reservation_service.mark_no_show_reservations, moment),
            ]
        )
        fresh = database.SessionLocal()
        try:
            marked = fresh.query(Reservation).filter(Reservation.id == approved.id).one()
            created = _occupying(fresh, user_id=user.id)
            unvoided = (
                fresh.query(Reservation)
                .filter(
                    Reservation.user_id == user.id,
                    Reservation.status == ReservationStatus.NO_SHOW,
                    Reservation.no_show_voided == 0,
                )
                .count()
            )
            marked_status = marked.status
            marked_updated = marked.update_time
            created_count = len(created)
            created_at = created[0].create_time if created else None
        finally:
            fresh.close()
        assert marked_status == ReservationStatus.NO_SHOW
        assert unvoided == 2
        assert created_count <= 1
        assert all(item[0] in {"ok", "biz"} for item in results)
        if created_count:
            allowed += 1
            assert created_at <= marked_updated
        else:
            refused += 1
            assert results[0][0] == "biz"
    assert refused >= 1, "扫描先提交时创建仍全部成功，用户锁没有挡住"
    logger.info("no-show race: refused=%s allowed=%s", refused, allowed)
    print(f"no-show race refused={refused} allowed={allowed}")


def test_cancel_versus_audit(db, clock):
    """取消和审核同时改一条待审核预约，只有一方成功。"""
    lab = _add_lab(db, "取消对审核", 20)
    student = _add_user(db, "cancel-student")
    item = Reservation(
        user_id=student.id,
        lab_id=lab.id,
        date="2026-06-01",
        start_time="10:00",
        end_time="11:00",
        purpose="personal",
        people_count=1,
        status=ReservationStatus.PENDING,
    )
    db.add(item)
    db.commit()
    db.refresh(item)

    def cancel(barrier):
        session = database.SessionLocal()
        try:
            barrier.wait(timeout=10)
            user = session.query(User).filter(User.id == student.id).one()
            reservation_service.cancel_reservation(session, user, item.id)
        finally:
            session.close()

    def audit(barrier):
        session = database.SessionLocal()
        try:
            barrier.wait(timeout=10)
            reservation_service.audit_reservation(
                session, item.id, ReservationStatus.APPROVED, None
            )
        finally:
            session.close()

    _one_winner(_run([cancel, audit]), "状态已变化")
    fresh = database.SessionLocal()
    try:
        saved = fresh.query(Reservation).filter(Reservation.id == item.id).one()
        assert saved.status in (
            ReservationStatus.CANCELLED,
            ReservationStatus.APPROVED,
        )
    finally:
        fresh.close()


def test_check_out_versus_auto_close(db, clock):
    """签退和自动收口都去改同一条使用中预约，最终只有一种完成状态。"""
    lab = _add_lab(db, "签退对收口", 20)
    student = _add_user(db, "checkout-student")
    item = Reservation(
        user_id=student.id,
        lab_id=lab.id,
        date="2026-06-01",
        start_time="08:00",
        end_time="10:00",
        purpose="personal",
        people_count=1,
        status=ReservationStatus.IN_USE,
        check_in_time=datetime(2026, 6, 1, 8, 5),
    )
    db.add(item)
    db.commit()
    db.refresh(item)

    def check_out(barrier):
        CLOCKS[threading.get_ident()] = datetime(2026, 6, 1, 11, 0)
        session = database.SessionLocal()
        try:
            barrier.wait(timeout=10)
            user = session.query(User).filter(User.id == student.id).one()
            reservation_service.check_out_reservation(session, user, item.id)
        finally:
            session.close()

    results = _run(
        [
            check_out,
            _service(
                reservation_service.auto_close_overdue_reservations,
                datetime(2026, 6, 1, 13, 0),
            ),
        ]
    )
    fresh = database.SessionLocal()
    try:
        saved = fresh.query(Reservation).filter(Reservation.id == item.id).one()
        status = saved.status
        auto_closed = saved.auto_closed
        check_out_time = saved.check_out_time
    finally:
        fresh.close()
    assert status == ReservationStatus.COMPLETED
    assert auto_closed in (0, 1)
    if auto_closed == 1:
        assert check_out_time is None
    else:
        assert check_out_time is not None
        assert results[0][0] == "ok"


def test_check_in_versus_no_show_scan(db, clock):
    """签到和爽约扫描同时写一条已通过预约，最终只保留一种状态。"""
    lab = _add_lab(db, "签到对爽约", 20)
    student = _add_user(db, "checkin-student")
    item = Reservation(
        user_id=student.id,
        lab_id=lab.id,
        date="2026-06-01",
        start_time="09:00",
        end_time="11:00",
        purpose="personal",
        people_count=1,
        status=ReservationStatus.APPROVED,
    )
    db.add(item)
    db.commit()
    db.refresh(item)

    def check_in(barrier):
        CLOCKS[threading.get_ident()] = datetime(2026, 6, 1, 9, 5)
        session = database.SessionLocal()
        try:
            barrier.wait(timeout=10)
            user = session.query(User).filter(User.id == student.id).one()
            reservation_service.check_in_reservation(session, user, item.id)
        finally:
            session.close()

    _run(
        [
            check_in,
            _service(
                reservation_service.mark_no_show_reservations,
                datetime(2026, 6, 1, 9, 20),
            ),
        ]
    )
    fresh = database.SessionLocal()
    try:
        saved = fresh.query(Reservation).filter(Reservation.id == item.id).one()
        status = saved.status
        check_in_time = saved.check_in_time
    finally:
        fresh.close()
    if status == ReservationStatus.IN_USE:
        assert check_in_time is not None
    else:
        assert status == ReservationStatus.NO_SHOW
        assert check_in_time is None


def test_void_no_show_once(db, clock):
    """两个管理员同时核销同一条爽约，只有一方成功。"""
    lab = _add_lab(db, "核销", 20)
    student = _add_user(db, "void-student")
    admin_a = _add_user(db, "void-admin-a", role="admin")
    admin_b = _add_user(db, "void-admin-b", role="admin")
    item = Reservation(
        user_id=student.id,
        lab_id=lab.id,
        date="2026-05-20",
        start_time="10:00",
        end_time="11:00",
        purpose="personal",
        people_count=1,
        status=ReservationStatus.NO_SHOW,
    )
    db.add(item)
    db.commit()
    db.refresh(item)

    def void(admin_id):
        def worker(barrier):
            session = database.SessionLocal()
            try:
                barrier.wait(timeout=10)
                admin = session.query(User).filter(User.id == admin_id).one()
                no_show_service.void_no_show(session, admin, item.id, "测试核销")
            finally:
                session.close()

        return worker

    _one_winner(_run([void(admin_a.id), void(admin_b.id)]), "该爽约记录已核销")
    fresh = database.SessionLocal()
    try:
        saved = fresh.query(Reservation).filter(Reservation.id == item.id).one()
        assert saved.no_show_voided == 1
        assert saved.voided_by in (admin_a.id, admin_b.id)
    finally:
        fresh.close()


def test_register_unique_username(db, clock):
    """两个连接同时注册同一个账号，users 里只有一行。"""

    def register(barrier):
        session = database.SessionLocal()
        try:
            barrier.wait(timeout=10)
            auth_service.register(
                session,
                RegisterRequest(username="race-user", password="secret1", name="race"),
            )
        finally:
            session.close()

    _one_winner(_run([register, register]), "账号已存在")
    fresh = database.SessionLocal()
    try:
        assert fresh.query(User).filter(User.username == "race-user").count() == 1
    finally:
        fresh.close()


def test_create_lab_unique_name(db, clock):
    """两个连接同时建同名实验室，labs 里只有一行。"""

    def create(barrier):
        session = database.SessionLocal()
        try:
            barrier.wait(timeout=10)
            lab_service.create_lab(
                session,
                LabCreateRequest(
                    name="同名实验室",
                    capacity=10,
                    open_time="08:00",
                    close_time="17:00",
                    status=1,
                    type=LabType.SHARED,
                ),
            )
        finally:
            session.close()

    _one_winner(_run([create, create]), "实验室已存在")
    fresh = database.SessionLocal()
    try:
        assert fresh.query(Lab).filter(Lab.name == "同名实验室").count() == 1
    finally:
        fresh.close()


def _create_named_equipment(lab_id, name):
    def worker(barrier):
        session = database.SessionLocal()
        try:
            barrier.wait(timeout=10)
            equipment_service.create_equipment(
                session,
                EquipmentCreateRequest(lab_id=lab_id, name=name, quantity=1),
            )
        finally:
            session.close()

    return worker


def test_create_equipment_global_name(db, clock):
    """新增时全库同名。两个实验室同时新增同名设备，只留下一台。"""
    first = _add_lab(db, "设备甲", 10)
    second = _add_lab(db, "设备乙", 10)
    _one_winner(
        _run(
            [
                _create_named_equipment(first.id, "全库示波器"),
                _create_named_equipment(second.id, "全库示波器"),
            ]
        ),
        "实验室设备已存在",
    )
    with _fresh() as fresh:
        assert fresh.query(Equipment).filter(Equipment.name == "全库示波器").count() == 1


def test_create_equipment_same_lab(db, clock):
    """同一实验室同时新增同名设备，只留下一台。"""
    lab = _add_lab(db, "设备同室", 10)
    results = _run(
        [
            _create_named_equipment(lab.id, "同室示波器"),
            _create_named_equipment(lab.id, "同室示波器"),
        ]
    )
    ok = [item for item in results if item[0] == "ok"]
    biz = [item for item in results if item[0] == "biz"]
    assert len(ok) == 1, results
    assert len(biz) == 1, results
    assert biz[0][1] in ("实验室设备已存在", "同一个实验室不能存在同名的设备")
    with _fresh() as fresh:
        assert fresh.query(Equipment).filter(Equipment.name == "同室示波器").count() == 1
