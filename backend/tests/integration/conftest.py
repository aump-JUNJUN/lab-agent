"""真实 MySQL 集成测试。父级 conftest 会先把引擎换成 SQLite，这里再绑回 lab_agent_test。"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine.url import make_url
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[2]

REQUIRED_INDEXES = (
    "uq_users_username",
    "uq_labs_name",
    "uq_equipment_lab_name",
)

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


def _test_url() -> str:
    return os.environ.get("TEST_DATABASE_URL", "").strip()


@pytest.fixture(scope="session")
def mysql_runtime():
    url = _test_url()
    if not url:
        pytest.skip("未设置 TEST_DATABASE_URL，集成测试不连接开发库")

    database_name = make_url(url).database
    if database_name != "lab_agent_test":
        pytest.fail(f"测试库名必须是 lab_agent_test，当前是 {database_name}")

    # 基线 6ba437437a7c 只 ALTER 已有表，空库无法 upgrade。
    # 按当前模型建表（含唯一约束），再把 Alembic 版本记到 head。
    import app.database as database

    bootstrap = create_engine(url)
    database.Base.metadata.create_all(bootstrap)
    bootstrap.dispose()

    env = os.environ.copy()
    env["DATABASE_URL"] = url
    subprocess.check_call(
        [sys.executable, "-m", "alembic", "stamp", "head"],
        cwd=BACKEND_ROOT,
        env=env,
    )

    engine = create_engine(
        url,
        pool_size=10,
        max_overflow=10,
        pool_pre_ping=True,
    )
    import app.database as database
    import app.services.reservation_service as reservation_service

    factory = sessionmaker(bind=engine, autoflush=False)
    database.engine = engine
    database.SessionLocal = factory
    reservation_service.SessionLocal = factory

    with engine.connect() as conn:
        version = conn.execute(text("SELECT VERSION()")).scalar()
        isolation = conn.execute(text("SELECT @@transaction_isolation")).scalar()
        current_db = conn.execute(text("SELECT DATABASE()")).scalar()
        found = set(
            conn.execute(
                text(
                    """
                    SELECT DISTINCT INDEX_NAME
                    FROM information_schema.STATISTICS
                    WHERE TABLE_SCHEMA = DATABASE()
                    """
                )
            ).scalars()
        )
    print(
        f"\nMySQL version={version} isolation={isolation} database={current_db}",
        file=sys.stderr,
    )
    missing = [name for name in REQUIRED_INDEXES if name not in found]
    if current_db != "lab_agent_test":
        pytest.fail(f"实际连上的库是 {current_db}")
    if missing:
        pytest.fail(f"测试库缺少唯一索引: {', '.join(missing)}")

    yield {"engine": engine, "version": version, "isolation": isolation}
    engine.dispose()


@pytest.fixture(autouse=True)
def clean_business_tables(mysql_runtime):
    engine = mysql_runtime["engine"]
    with engine.begin() as conn:
        for name in BUSINESS_TABLES:
            conn.execute(text(f"DELETE FROM {name}"))
    yield


@pytest.fixture
def db(mysql_runtime):
    """覆盖父级 fixture。只清空数据，不 drop_all。"""
    import app.database as database

    session = database.SessionLocal()
    try:
        yield session
    finally:
        session.close()
