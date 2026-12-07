"""FastAPI 应用入口：生命周期、CORS、访问日志、异常处理与静态资源。"""

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from app.config import UPLOAD_DIR
from app.models.user import User
from app.models.lab import Lab
from app.models.equipment import Equipment
from app.models.reservation import Reservation, ReservationItem
from app.models.lab_schedule import LabClosure, LabOpenSchedule
from app.models.training import TrainingRecord
from app.models.request_idempotency import RequestIdempotency
from app.database import Base, engine
from app.api import api
from starlette.middleware.cors import CORSMiddleware
from app.common.exceptions import (
    BusinessException,
    bussiness_excpetion_hadler,
    http_excpetion_hadler,
    validation_excpetion_hadler,
    global_excpetion_hadler,
)
from app.common.logging_config import setup_logging
from app.services import kb_service, reservation_service

setup_logging()
logger = logging.getLogger(__name__)

Base.metadata.create_all(bind=engine)  # 开发期自动建表；生产应依赖 Alembic 迁移


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动：知识库预热 → checkpointer → 预约扫描；关闭时反向清理。

    checkpointer 在 lifespan 内局部导入，避开循环依赖，并保证事件循环已就绪后再建连。
    """
    logger.info("application starting")
    try:
        await asyncio.to_thread(kb_service.warmup)
    except Exception:
        logger.exception("kb warmup failed, continue startup")

    from harness_engineering.api_view.checkpointer import (
        close_checkpointer,
        init_checkpointer,
    )

    # 初始化失败只记在模块内；业务 API 照常启动，AI 入口取 saver 时再 fail-closed。
    await init_checkpointer()

    task = asyncio.create_task(reservation_service.run_reservation_scan())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)  # 吞掉 CancelledError
        await close_checkpointer()


app = FastAPI(lifespan=lifespan)

origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,  # 勿用 ["*"]（与 credentials 不兼容）
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api)


def _slow_request_ms() -> float:
    """慢请求阈值（毫秒）；未设置或非法时默认 3000。"""
    raw = os.getenv("SLOW_REQUEST_MS")
    if raw is None or not raw.strip():
        return 3000.0
    try:
        return float(raw)
    except ValueError:
        return 3000.0


@app.middleware("http")
async def access_log(request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    cost_ms = (time.perf_counter() - start) * 1000
    business_message = getattr(request.state, "business_message", None)
    if business_message is None:
        logger.info(
            "%s %s -> %s %.1fms",
            request.method,
            request.url.path,
            response.status_code,
            cost_ms,
        )
    else:
        reason = getattr(request.state, "business_reason", None) or "-"
        logger.info(
            "%s %s -> %s %.1fms business message=%s code=%s reason=%s",
            request.method,
            request.url.path,
            response.status_code,
            cost_ms,
            business_message,
            getattr(request.state, "business_code", None),
            reason,
        )
    # 连接已归还；pool 数字反映其他请求占用，仅慢请求打点。
    if cost_ms >= _slow_request_ms():
        logger.warning(
            "slow %s %s %.1fms pool: %s",
            request.method,
            request.url.path,
            cost_ms,
            engine.pool.status(),
        )
    return response


app.add_exception_handler(BusinessException, bussiness_excpetion_hadler)
app.add_exception_handler(HTTPException, http_excpetion_hadler)
app.add_exception_handler(RequestValidationError, validation_excpetion_hadler)
# 全局兜底须最后注册
app.add_exception_handler(Exception, global_excpetion_hadler)

app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")


@app.get("/")
def root():
    return {"message": "FastAPI工程正在运行中"}
