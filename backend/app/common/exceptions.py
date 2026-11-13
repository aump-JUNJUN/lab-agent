import logging

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.common.response import Response

logger = logging.getLogger(__name__)


def _request_bits(request: Request | None) -> tuple[str, str]:
    """请求可能在单测里被传成 None，日志仍要能写。"""
    if request is None:
        return "-", "-"
    path = getattr(getattr(request, "url", None), "path", "-")
    return getattr(request, "method", "-"), path



"""
没有这个自定义 handler 时：BusinessException 对 FastAPI 只是普通未处理异常。
一般会走全局 500（你们若也没注册 Exception handler，就是框架默认页）。
"""
class BusinessException(Exception):
    """自定义的业务异常"""

    def __init__(
        self,
        message: str,
        code: int = 500,
        reason_code: str | None = None,
        details: dict | None = None,
    ):
        self.message = message
        self.code = code
        self.reason_code = reason_code
        self.details = details or {}
        super().__init__(message)


async def bussiness_excpetion_hadler(request: Request, exc: BusinessException):
    """自定义业务异常处理器"""
    method, path = _request_bits(request)
    # 业务拒绝的 HTTP 状态仍是 200。文案放到本次请求上，访问日志才能和成功分开。
    # 单测有时不传 request，那种调用只检查响应，不写 state。
    if request is not None:
        request.state.business_message = exc.message
        request.state.business_code = exc.code
        request.state.business_reason = exc.reason_code
    logger.info(
        "business rejected: %s %s code=%s reason=%s message=%s",
        method,
        path,
        exc.code,
        exc.reason_code,
        exc.message,
    )
    data = None
    if exc.reason_code:
        data = {
            "reason_code": exc.reason_code,
            "details": exc.details or {},
        }
    return JSONResponse(
        status_code=200,
        content=Response.error(
            code=exc.code,
            message=exc.message,
            data=data,
        ).model_dump(),
    )


async def http_excpetion_hadler(request: Request, exc: HTTPException):
    """Http异常处理器"""
    method, path = _request_bits(request)
    if exc.status_code >= 500:
        logger.warning(
            "http error: %s %s -> %s %s",
            method,
            path,
            exc.status_code,
            exc.detail,
        )
    else:
        logger.info(
            "http error: %s %s -> %s %s",
            method,
            path,
            exc.status_code,
            exc.detail,
        )
    return JSONResponse(
        status_code=exc.status_code,
        content=Response.error(code=exc.status_code, message=exc.detail).model_dump(),
    )


async def validation_excpetion_hadler(request: Request, exc: RequestValidationError):
    """参数异常处理器"""
    fields = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ()))
        fields.append(loc or err.get("type", ""))
    method, path = _request_bits(request)
    logger.info(
        "validation error: %s %s fields=%s",
        method,
        path,
        fields[:8],
    )
    return JSONResponse(
        status_code=422,
        content=Response.error(code=422, message="请求参数校验错误").model_dump(),
    )


async def global_excpetion_hadler(request: Request, exc: Exception):
    """全局异常处理器"""
    method, path = _request_bits(request)
    logger.exception("unhandled error: %s %s", method, path)
    return JSONResponse(
        status_code=500,
        content=Response.error(code=500, message="服务器内部错误").model_dump(),
    )
