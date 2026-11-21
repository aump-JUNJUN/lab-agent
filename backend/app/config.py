from pydantic_settings import BaseSettings, SettingsConfigDict
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent  # 后端项目的根路径


class Settings(BaseSettings):
    DATABASE_URL: str
    JWT_SECRET_KEY: str
    JWT_EXPIRE_HOURS: int = 24
    JWT_ALGORITHM: str = "HS256"
    LLM_API_KEY: str
    LLM_MODEL: str
    LLM_BASE_URL: str
    # 评分专用模型；未配置时回退到 LLM_MODEL
    LAB_RUBRIC_MODEL: str | None = None
    # L0.4：关闭时 /api/ai/chat/stream 退回占位实现
    LAB_AGENT_ENABLED: bool = False
    # L2.1：创建接口幂等开关。默认开启；关闭后忽略 Idempotency-Key。
    LAB_AGENT_IDEMPOTENCY_ENABLED: bool = True
    # 账本保留时长；清理任务按 create_time 删除。
    LAB_AGENT_IDEMPOTENCY_RETAIN_HOURS: int = 24
    # processing 超过该秒数视为进程中断，可被同 key 请求接管。
    # 超过之后，认为上一次已经中断了。这次把原来那一行接过来，刷新它的更新时间，然后重新做创建。账本还是同一行，不会变成两行。
    LAB_AGENT_IDEMPOTENCY_PROCESSING_STALE_SECONDS: int = 300

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env", env_file_encoding="utf-8"
    )


settings = Settings()

UPLOAD_DIR = BASE_DIR / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
MAX_FILE_SIZE = 100 * 1024 * 1024  # 100M


ALLOWED_EXTENSIONS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".zip",
}
