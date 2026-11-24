import sys
import types
from datetime import datetime
from pathlib import Path
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

config = types.ModuleType("app.config")
config.BASE_DIR = BACKEND_ROOT
config.UPLOAD_DIR = BACKEND_ROOT / "uploads"
config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
config.MAX_FILE_SIZE = 100 * 1024 * 1024
config.ALLOWED_EXTENSIONS = {".jpg", ".png", ".pdf"}
class _TestSettings:
    """测试用配置。checkpointer_enabled 的规则和生产 Settings 一致。"""

    def __init__(self) -> None:
        self.DATABASE_URL = "sqlite://"
        self.JWT_SECRET_KEY = "phase1-tests-only-32-characters-xx"
        self.JWT_EXPIRE_HOURS = 1
        self.JWT_ALGORITHM = "HS256"
        self.LLM_API_KEY = "unused"
        self.LLM_MODEL = "mock-model"
        self.LAB_RUBRIC_MODEL = "mock-rubric-model"
        self.LLM_BASE_URL = "http://127.0.0.1/unused"
        self.LAB_AGENT_ENABLED = False
        self.LAB_AGENT_IDEMPOTENCY_ENABLED = True
        self.LAB_AGENT_IDEMPOTENCY_RETAIN_HOURS = 24
        self.LAB_AGENT_IDEMPOTENCY_PROCESSING_STALE_SECONDS = 300
        self.LAB_AGENT_WRITE_ENABLED = False
        self.LAB_AGENT_WRITE_HTTP_ENABLED = False
        self.LAB_AGENT_CHECKPOINTER_ENABLED = None
        self.LAB_AGENT_CHECKPOINTER_BACKEND = "sqlite"
        self.LAB_AGENT_CHECKPOINTER_PATH = "data/agent/checkpoints.sqlite"
        self.LAB_AGENT_INTERRUPT_TTL_SECONDS = 900
        self.LAB_AGENT_THREAD_LOCK_TIMEOUT_SECONDS = 5

    @property
    def checkpointer_enabled(self) -> bool:
        if self.LAB_AGENT_CHECKPOINTER_ENABLED is None:
            return self.LAB_AGENT_WRITE_ENABLED
        return self.LAB_AGENT_CHECKPOINTER_ENABLED


config.settings = _TestSettings()
sys.modules["app.config"] = config

kb = types.ModuleType("app.services.kb_service")
kb.search = lambda **kwargs: ""
kb.search_hits = lambda query, top_k=2: []
kb.warmup = lambda: None
sys.modules["app.services.kb_service"] = kb

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.database as database

# TestClient 跨线程访问；StaticPool 保证内存库只有一份连接。
database.engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
database.SessionLocal = sessionmaker(bind=database.engine, autoflush=False)

from app.database import Base, SessionLocal, engine
from app.models.equipment import Equipment
from app.models.lab import Lab
from app.models.lab_schedule import LabClosure, LabOpenSchedule
from app.models.training import TrainingRecord
from app.models.request_idempotency import RequestIdempotency
from app.models.user import User
from app.schemas.reservation import ReservationCreateRequest


@pytest.fixture
def db():
    Base.metadata.create_all(engine)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(engine)


@pytest.fixture
def frozen_now(monkeypatch):
    import app.utils.datetime_utils as datetime_utils

    real = datetime

    class FrozenDateTime(real):
        @classmethod
        def now(cls, tz=None):
            return real(2026, 6, 1, 12, 0)

    monkeypatch.setattr(datetime_utils, "datetime", FrozenDateTime)
    return real(2026, 6, 1, 12, 0)


@pytest.fixture
def student(db):
    user = User(
        username="student",
        password="unused",
        name="student",
        role="student",
        status=1,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture
def admin(db):
    user = User(
        username="admin",
        password="unused",
        name="admin",
        role="admin",
        status=1,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture
def shared_lab(db):
    lab = Lab(
        name="共享实验室",
        capacity=20,
        open_time="08:00",
        close_time="18:00",
        status=1,
        type="shared",
    )
    db.add(lab)
    db.commit()
    db.refresh(lab)
    return lab


@pytest.fixture
def exclusive_lab(db):
    lab = Lab(
        name="独占实验室",
        capacity=20,
        open_time="08:00",
        close_time="18:00",
        status=1,
        type="exclusive",
    )
    db.add(lab)
    db.commit()
    db.refresh(lab)
    return lab


@pytest.fixture
def make_equipment(db):
    def _make(lab, name="示波器", quantity=1, status=1):
        item = Equipment(
            lab_id=lab.id, name=name, quantity=quantity, status=status
        )
        db.add(item)
        db.commit()
        db.refresh(item)
        return item

    return _make


@pytest.fixture
def equipment(make_equipment, shared_lab):
    return make_equipment(shared_lab, name="示波器", quantity=3)


@pytest.fixture
def make_request(shared_lab):
    def _make(**overrides):
        payload = {
            "lab_id": shared_lab.id,
            "date": "2099-01-01",
            "start_time": "10:00",
            "end_time": "11:00",
            "purpose": "personal",
            "people_count": 1,
            "items": [],
        }
        payload.update(overrides)
        return ReservationCreateRequest(**payload)

    return _make


@pytest.fixture(autouse=True)
def _disable_agent_trace(monkeypatch):
    """默认关 trace，避免全量测试往 backend/data 写文件。"""
    monkeypatch.setenv("LAB_AGENT_TRACE_ENABLED", "false")
    from harness_engineering.api_view.trace_recorder import reset_trace_writer

    reset_trace_writer()
    yield
    reset_trace_writer()
