import logging
import os
from logging.config import dictConfig


def setup_logging(level: str | None = None):
    """级别来源：显式参数 > 环境变量 LOG_LEVEL > 默认 INFO。"""
    level = (level or os.getenv("LOG_LEVEL") or "INFO").upper()
    dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "default": {
                    "format": "%(asctime)s %(levelname)s %(name)s %(message)s"
                }
            },
            "handlers": {
                "console": {
                    "class": "logging.StreamHandler",
                    "formatter": "default",
                }
            },
            "root": {
                "level": level,
                "handlers": ["console"],
            },
        }
    )
    # 第三方库默认降噪；排 SQL 时再临时调高
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    # 访问日志改由应用中间件输出（带耗时），避免和 uvicorn.access 双份刷屏
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
