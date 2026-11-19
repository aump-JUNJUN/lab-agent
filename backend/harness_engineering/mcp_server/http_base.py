"""MCP → 业务 API 的 HTTP 封装：取 Authorization、解包 Response、统一错误码。"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx
from fastmcp import Context  # 更多的是一种依赖注入的相关内容
from fastmcp.exceptions import ToolError

from .server_config import HTTP_MAX_CONNECTIONS, HTTP_TIMEOUT, LAB_API_BASE_URL

logger = logging.getLogger("lab_agent.mcp.http")

# 可被 stream_adapter 检索的错误标记（JSON 字符串）
# 老接口还是原来的 {code, message, data}。MCP 发现失败后，改写成 error_code 加一句短原因，用 ToolError 交回给模型。
AUTH_REQUIRED = json.dumps(
    {"error_code": "AUTH_REQUIRED", "message": "缺少 Authorization"},
    ensure_ascii=False,
)
AUTH_EXPIRED = json.dumps(
    {"error_code": "AUTH_EXPIRED", "message": "登录已过期或无效"},
    ensure_ascii=False,
)
UPSTREAM_UNAVAILABLE = json.dumps(
    {"error_code": "UPSTREAM_UNAVAILABLE", "message": "上游业务服务不可用"},
    ensure_ascii=False,
)
BAD_RESPONSE = json.dumps(
    {"error_code": "BAD_RESPONSE", "message": "上游返回无法解析"},
    ensure_ascii=False,
)
BUSINESS_ERROR_HTTP = json.dumps(
    {"error_code": "BUSINESS_ERROR", "message": "上游 HTTP 状态异常"},
    ensure_ascii=False,
)
BUSINESS_ERROR = json.dumps(
    {"error_code": "BUSINESS_ERROR", "message": "业务查询未成功"},
    ensure_ascii=False,
)
FORWARDED_REASON_CODES = {
    "KB_UNAVAILABLE": json.dumps(
        {"error_code": "KB_UNAVAILABLE", "message": "知识库暂时不可用"},
        ensure_ascii=False,
    ),
}

_client: httpx.AsyncClient | None = None


def get_auth_header(ctx: Context) -> str:
    """只从 Context 请求头取 Authorization；缺失则 AUTH_REQUIRED。"""
    request = getattr(ctx.request_context, "request", None)
    auth = request.headers.get("authorization") if request else None
    if not auth:
        raise ToolError(AUTH_REQUIRED)
    return auth


def get_client() -> httpx.AsyncClient:
    """懒创建全局 httpx 客户端；Authorization 不得写进 client.headers。"""
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            base_url=LAB_API_BASE_URL,
            timeout=httpx.Timeout(HTTP_TIMEOUT, connect=2.0),
            limits=httpx.Limits(
                max_connections=HTTP_MAX_CONNECTIONS,
                max_keepalive_connections=10,
            ),
            trust_env=False,
        )
    return _client


async def close_client() -> None:
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


async def _send(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    auth: str,
) -> Any:
    """发一次业务请求。auth 只挂在这一次请求上，不进全局 client。"""
    clean = {k: v for k, v in (params or {}).items() if v is not None}
    started = time.perf_counter()
    try:
        response = await get_client().request(
            method,
            path,
            params=clean if params is not None else None,
            json=json_body,
            headers={"Authorization": auth},
        )
    except (httpx.TimeoutException, httpx.HTTPError) as exc:
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.warning(
            "upstream error path=%s elapsed_ms=%s err=%s",
            path,
            elapsed_ms,
            exc.__class__.__name__,
        )
        raise ToolError(UPSTREAM_UNAVAILABLE) from exc
    return _unwrap(response, path, started)


def _unwrap(response: httpx.Response, path: str, started: float) -> Any:
    elapsed_ms = int((time.perf_counter() - started) * 1000)

    if response.status_code == 401:
        logger.info("upstream 401 path=%s elapsed_ms=%s", path, elapsed_ms)
        raise ToolError(AUTH_EXPIRED)

    if response.status_code >= 500:
        logger.warning(
            "upstream 5xx path=%s status=%s elapsed_ms=%s",
            path,
            response.status_code,
            elapsed_ms,
        )
        raise ToolError(UPSTREAM_UNAVAILABLE)

    if response.status_code != 200:
        logger.warning(
            "upstream http path=%s status=%s elapsed_ms=%s",
            path,
            response.status_code,
            elapsed_ms,
        )
        raise ToolError(BUSINESS_ERROR_HTTP)

    try:
        payload = response.json()
    except ValueError as exc:
        logger.warning("upstream bad json path=%s elapsed_ms=%s", path, elapsed_ms)
        raise ToolError(BAD_RESPONSE) from exc

    if not isinstance(payload, dict):
        raise ToolError(BAD_RESPONSE)
    if payload.get("code") != 200:
        logger.info(
            "upstream business code path=%s code=%s elapsed_ms=%s",
            path,
            payload.get("code"),
            elapsed_ms,
        )
        data = payload.get("data")
        reason_code = data.get("reason_code") if isinstance(data, dict) else None
        if reason_code in FORWARDED_REASON_CODES:
            raise ToolError(FORWARDED_REASON_CODES[reason_code])
        raise ToolError(BUSINESS_ERROR)

    logger.info(
        "upstream ok path=%s status=%s elapsed_ms=%s",
        path,
        response.status_code,
        elapsed_ms,
    )
    return payload.get("data")


async def api_get(
    path: str,
    params: dict[str, Any] | None = None,
    *,
    auth: str,
) -> Any:
    """GET 业务 FastAPI，解包统一响应，成功只返回 data。

    auth 必须每次调用传入，绝不能写进全局 httpx client.headers。
    日志只记 path / status / 耗时，不打印 token、不打印响应正文。
    """
    return await _send("GET", path, params=params or {}, auth=auth)


async def api_post(
    path: str,
    json_body: dict[str, Any] | None = None,
    *,
    auth: str,
) -> Any:
    """POST 业务 FastAPI。语义与 api_get 相同，body 不进 URL。"""
    return await _send("POST", path, json_body=json_body, auth=auth)
