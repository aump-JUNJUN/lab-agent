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

Base.metadata.create_all(bind=engine)  # 自动帮我们创数据库表



"""
lifespan 生命周期管理中的钩子
1. 启动项目时，执行 kb_service.warmup
2. 启动项目时，执行 reservation_service.run_reservation_scan
3. 关闭项目时，取消 reservation_service.run_reservation_scan
4. 关闭项目时，等待 reservation_service.run_reservation_scan 完成
5. 关闭项目时，取消 kb_service.warmup
6. 关闭项目时，等待 kb_service.warmup 完成
"""

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("application starting")
    try:
        await asyncio.to_thread(kb_service.warmup)
    except Exception:
        logger.exception("kb warmup failed, continue startup")


    """
    1. 完美卡准生命周期节点
    lifespan 函数内部的代码，只有在 Uvicorn 启动、事件循环已经完全跑起来之后才会被执行。
    此时执行 from ... import init_checkpointer：
    不仅避开了循环依赖。
    而且保证了 checkpointer.py 被加载时，底层的异步环境已经绝对安全。
    2. 模块级单例的“按需实例化”
    正如我们之前讨论的，checkpointer.py 内部维护着 _saver 这个全局单例。
    局部导入确保了：只有当 FastAPI 真正启动，准备迎接流量时，才会去加载这个模块并触发 init_checkpointer() 建立 SQLite 连接。如果在导入阶段就建连，连接可能会因为长时间闲置而被操作系统回收。
    """
    
    from harness_engineering.api_view.checkpointer import (
        close_checkpointer,
        init_checkpointer,
    )

    # 失败只记在模块里。业务 API 照常起来，AI 入口在取 saver 时再 fail closed。
    await init_checkpointer()

    # 启动项目开启异步的扫描任务
    task = asyncio.create_task(reservation_service.run_reservation_scan())
    try:  #仅仅是上了一层保护壳的内容呀，真正要做的事情是在finally中完成的
        yield
    finally:
        task.cancel()  # 关闭项目同时取消异步任务
        await asyncio.gather(
            task, return_exceptions=True
        )  # 取消任务不再把 CanceledError 抛给 lifespan
        await close_checkpointer()


app = FastAPI(lifespan=lifespan)

origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,  # 允许的前端源，不要直接写 ["*"]
    allow_credentials=True,  # ✅ 关键：允许前端携带 Authorization token
    allow_methods=["*"],  # 允许所有请求方法 GET POST PUT DELETE OPTIONS
    allow_headers=["*"],  # 允许所有请求头（包含Authorization）
)

app.include_router(api)


def _slow_request_ms() -> float:
    """未设置或写错时用 3000。可约、列表的 P95 低于这条线，创建的长尾会标出来。"""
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
    # 本次会话已经归还。池里的数字是其他请求还占着的连接，只在慢请求上打。
    if cost_ms >= _slow_request_ms():
        logger.warning(
            "slow %s %s %.1fms pool: %s",
            request.method,
            request.url.path,
            cost_ms,
            engine.pool.status(),
        )
    return response


# 注册异常处理器
app.add_exception_handler(BusinessException, bussiness_excpetion_hadler)
app.add_exception_handler(HTTPException, http_excpetion_hadler)
app.add_exception_handler(RequestValidationError, validation_excpetion_hadler)
# 全局的异常兜底，必须放在最后注册！！
app.add_exception_handler(Exception, global_excpetion_hadler)

# 挂载静态的文件目录  http://127.0.0.1:8000/uploads/xxx.jpg
app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")


@app.get("/")
def root():
    return {"message": "FastAPI工程正在运行中"}
