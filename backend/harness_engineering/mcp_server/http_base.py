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


async def api_get(
    path: str,
    params: dict[str, Any] | None = None,
    *,
    auth: str,
) -> Any:
    """GET 业务 FastAPI，解包统一响应，成功只返回 data。

    调用方（lab_tools / training_tools）典型用法：
        data = await api_get("/api/lab/list", {...}, auth=get_auth_header(ctx))

    设计要点：
    - auth 必须每次调用传入（来自 MCP Context 的 Authorization），
      绝不能写进全局 httpx client.headers，否则会串用户。
    - 业务侧约定 body 为 {code, message, data}；这里只把 data 还给工具。
    - 失败一律转成 ToolError(JSON 字符串)，方便 stream_adapter 按 error_code 识别
      （如 AUTH_EXPIRED → 终止 SSE 并 invalidate 缓存）。
    - 日志只记 path / status / 耗时，不打印 token、不打印响应正文。
    """
    # None 的查询参数不传给上游（避免 ?keywords=None 这类脏参数）
    clean = {k: v for k, v in (params or {}).items() if v is not None}
    started = time.perf_counter()
    try:
        # base_url 在 get_client() 里已配好（LAB_API_BASE_URL，默认 :8000）
        # Authorization 只挂在这一次请求上
        response = await get_client().get(
            path,
            params=clean,
            headers={"Authorization": auth},
        )
    except (httpx.TimeoutException, httpx.HTTPError) as exc:
        # 连不上 / 超时 / 传输错误 → 统一当成上游不可用
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.warning(
            "upstream error path=%s elapsed_ms=%s err=%s",
            path,
            elapsed_ms,
            exc.__class__.__name__,
        )
        raise ToolError(UPSTREAM_UNAVAILABLE) from exc

    elapsed_ms = int((time.perf_counter() - started) * 1000)

    # ---- HTTP 层状态码 ----
    if response.status_code == 401:
        # JWT 过期或无效：流适配器看到 AUTH_EXPIRED 会停推并清 Agent 缓存
        logger.info("upstream 401 path=%s elapsed_ms=%s", path, elapsed_ms)
        raise ToolError(AUTH_EXPIRED)

    if response.status_code >= 500:
        # 业务服务挂了或内部错误
        logger.warning(
            "upstream 5xx path=%s status=%s elapsed_ms=%s",
            path,
            response.status_code,
            elapsed_ms,
        )
        raise ToolError(UPSTREAM_UNAVAILABLE)
        
    if response.status_code != 200:
        # 其它非 200（如 404/403 的 HTTP 形态）→ 笼统业务 HTTP 错误
        logger.warning(
            "upstream http path=%s status=%s elapsed_ms=%s",
            path,
            response.status_code,
            elapsed_ms,
        )
        raise ToolError(BUSINESS_ERROR_HTTP)

    # ---- Body：必须是 JSON 对象，且业务 code == 200 ----
    try:
        payload = response.json()
    except ValueError as exc:
        logger.warning("upstream bad json path=%s elapsed_ms=%s", path, elapsed_ms)
        raise ToolError(BAD_RESPONSE) from exc

    if not isinstance(payload, dict):
        raise ToolError(BAD_RESPONSE)
    if payload.get("code") != 200:
        # HTTP 200 但业务 code 不是 200。短原因给模型和 trace，不把页面文案送进聊天框。
        logger.info(
            "upstream business code path=%s code=%s elapsed_ms=%s",
            path,
            payload.get("code"),
            elapsed_ms,
        )

        # http_base 按这个格式写，stream_adapter 的 _parse_tool_error 按这个格式读。两边约定好了，模型拿到的就是这段文字。
        raise ToolError(
            json.dumps(
                {
                    "error_code": "BUSINESS_ERROR",
                    "message": "业务查询未成功",
                },
                ensure_ascii=False,
            )
        )

    logger.info(
        "upstream ok path=%s status=%s elapsed_ms=%s",
        path,
        response.status_code,
        elapsed_ms,
    )
    # 工具只关心 data（list/total 或单条对象）；外层包装剥掉
    return payload.get("data")
