"""
MCP 工具到业务 API 的 HTTP 层：取本次 Authorization、发一次请求、把响应收成工具结果。

工具函数不直接使用 httpx。它们调用 api_get / api_post / api_put，成功时只拿回
业务信封里的 data。失败不抛后端原来的异常，而是抛 ToolError，内容是一段 JSON：
error_code 加一句短 message。

这段 JSON 就是模型下一次生成时看到的上下文。预约有没有写成，由这次 HTTP 和后端状态决定；
模型看不到数据库，它只能根据工具交回来的这段文字决定下一步说什么、查什么、还是停下来。
所以这里的错误码要分成「确定没写成」「确定写失败了」「根本不知道写没写成」三种，
文案要告诉它下一步该做什么。笼统的「出错了」会让它猜，猜错就可能再发一次写请求。

只发一次，不重试，不换钥匙。日志只记路径、状态码和耗时，不记 token、请求体和幂等键。

身份：Authorization 从这一次 MCP 请求的头里取，挂在这一次业务请求上。
全局 httpx client 不保存 token，避免下一个用户沿用上一个用户的登录凭证。
额外请求头可以带 Idempotency-Key，不能覆盖 Authorization。

读和写用两套错误，因为读失败可以再查，写失败可能已经落库：

- 读（api_get，以及 api_post 默认 write=False，知识库检索走这里）
  没带 token → AUTH_REQUIRED
  401 → AUTH_EXPIRED
  超时、网络错误、HTTP 5xx → UPSTREAM_UNAVAILABLE
  HTTP 200 但内容不是合法信封 → BAD_RESPONSE
  其它 HTTP 状态 → BUSINESS_ERROR，「上游 HTTP 状态异常」
  HTTP 200 且信封 code 不是 200 → BUSINESS_ERROR，「业务查询未成功」
  知识库的 KB_UNAVAILABLE 原样转发

- 写（api_post(..., write=True) 和全部 api_put）
  401 仍是 AUTH_EXPIRED，登录无效，写没有发生
  超时、网络错误、HTTP 5xx、3xx、HTTP 200 但 JSON 坏了 → WRITE_RESULT_UNKNOWN
  这些情况下写可能已经成功，只是响应没回来，所以不能说「上游不可用」
  HTTP 4xx，或 HTTP 200 且信封 code 不是 200 → 业务已经明确拒绝，写没有发生
  文案用后端的 message。幂等三个码 IDEMPOTENCY_KEY_REUSED / IN_PROGRESS / KEY_INVALID
  直接当作 error_code，其余业务拒绝是 BUSINESS_ERROR，并带上 reason_code
  后端 BusinessException 常常是 HTTP 200、信封 code=500。这是业务拒绝，不是上游 5xx

WRITE_RESULT_UNKNOWN 在这里是统一文案。创建、取消、签到、签退要查哪里，
由工具层 rewrite_write_unknown 换成各自的一句，错误码不变。
"""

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
# 读路径的两种 BUSINESS_ERROR。写路径不使用这两句固定文案，写失败走 _business_error，带后端 message。
BUSINESS_ERROR_HTTP = json.dumps(
    {"error_code": "BUSINESS_ERROR", "message": "上游 HTTP 状态异常"},
    ensure_ascii=False,
)
BUSINESS_ERROR = json.dumps(
    {"error_code": "BUSINESS_ERROR", "message": "业务查询未成功"},
    ensure_ascii=False,
)
# 写路径专用。读超时仍用 UPSTREAM_UNAVAILABLE，不能拿来描述「写没写成功」。
# HTTP 层不知道这次是创建、取消、签到还是签退，所以文案只说「请先查询当前状态」。
# 工具层 rewrite_write_unknown 只在 error_code 正好是这一码时改 message，错误码不动。
# BUSINESS_ERROR、AUTH_EXPIRED、幂等三个码都不是这段 JSON，不会被改写。
WRITE_RESULT_UNKNOWN = json.dumps(
    {"error_code": "WRITE_RESULT_UNKNOWN", "message": "写请求结果未知，请先查询当前状态"},
    ensure_ascii=False,
)
# 这三个是后端已经明确拒绝、写没有发生。原样当 error_code，模型才分得清钥匙冲突和普通业务拒绝。
_FORWARD_AS_ERROR_CODE = frozenset(
    {
        "IDEMPOTENCY_KEY_REUSED",
        "IDEMPOTENCY_IN_PROGRESS",
        "IDEMPOTENCY_KEY_INVALID",
    }
)
# 读路径上要原样交给模型的 reason_code。写路径不走这里。
FORWARDED_REASON_CODES = {
    "KB_UNAVAILABLE": json.dumps(
        {"error_code": "KB_UNAVAILABLE", "message": "知识库暂时不可用"},
        ensure_ascii=False,
    ),
}

_client: httpx.AsyncClient | None = None


def get_auth_header(ctx: Context) -> str:
    """只从 Context 请求头取 Authorization；缺失则 AUTH_REQUIRED。"""
    # 没有请求对象或没有这个头，都当成没登录。后面的 HTTP 不会发出去。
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
            # 总超时用配置；连接单独 2 秒，避免连不上时把整段读超时耗完。
            timeout=httpx.Timeout(HTTP_TIMEOUT, connect=2.0),
            limits=httpx.Limits(
                max_connections=HTTP_MAX_CONNECTIONS,
                max_keepalive_connections=10,
            ),
            # 不读 HTTP_PROXY 之类的环境变量，避免请求被代理到别的地址。
            trust_env=False,
        )
    return _client


async def close_client() -> None:
    """进程退出时关掉连接池。已经关掉就跳过，避免重复关闭。"""
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


def _short(message: str | None, limit: int = 200) -> str:
    """后端 message 截到 200 字再交给模型。空的用一句确定写失败的默认文案。"""
    text = (message or "").strip()
    return text[:limit] if text else "业务写入未成功"


def _json_or_none(response: httpx.Response) -> dict | None:
    """4xx 正文能解析才取 message。解析失败或不是对象，就当没有信封，不因此改成结果未知。"""
    try:
        payload = response.json()
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _message(payload: dict | None) -> str:
    return _short(payload.get("message") if payload else None)


def _reason(payload: dict | None) -> str | None:
    """reason_code 只从信封 data 里取。没有、不是字符串、空串，都当成没有原因码。"""
    data = payload.get("data") if payload else None
    if isinstance(data, dict):
        code = data.get("reason_code")
        if isinstance(code, str) and code:
            return code
    return None


def _business_error(message: str, reason_code: str | None) -> str:
    """写失败的确定结果。幂等三个码原样当 error_code，其余业务拒绝带上 reason_code。"""
    error_code = "BUSINESS_ERROR"
    if reason_code in _FORWARD_AS_ERROR_CODE:
        error_code = reason_code
    payload: dict[str, str] = {
        "error_code": error_code,
        "message": message,
    }
    # 幂等码已经占了 error_code，不再重复塞一个 reason_code。
    if reason_code and error_code == "BUSINESS_ERROR":
        payload["reason_code"] = reason_code
    return json.dumps(payload, ensure_ascii=False)


def _request_headers(auth: str, headers: dict[str, str] | None) -> dict[str, str]:
    """Authorization 只来自本次调用。额外头不能覆盖它。"""
    # 先放登录凭证，再合额外头。调用方传来的 Authorization 直接丢掉。
    request_headers = {"Authorization": auth}
    for key, value in (headers or {}).items():
        if key.lower() == "authorization":
            continue
        request_headers[key] = value
    return request_headers


async def _send(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    auth: str,
    headers: dict[str, str] | None = None,
    write: bool = False,
) -> Any:
    """发一次业务请求。auth 只挂在这一次请求上，不进全局 client。"""
    # None 的查询参数不发出去，避免 URL 上出现空值。
    clean = {k: v for k, v in (params or {}).items() if v is not None}
    started = time.perf_counter()
    try:
        response = await get_client().request(
            method,
            path,
            params=clean if params is not None else None,
            json=json_body,
            headers=_request_headers(auth, headers),
        )
    except (httpx.TimeoutException, httpx.HTTPError) as exc:
        # 请求没拿到响应。读可以再说「上游不可用」；写可能已经落库，只能说结果未知。
        # 日志只记异常类名，不记 token、请求体和幂等键。这里不重试。
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        logger.warning(
            "upstream %s error path=%s elapsed_ms=%s err=%s",
            "write" if write else "read",
            path,
            elapsed_ms,
            exc.__class__.__name__,
        )
        if write:
            raise ToolError(WRITE_RESULT_UNKNOWN) from exc
        raise ToolError(UPSTREAM_UNAVAILABLE) from exc
    return _unwrap(response, path, started, write=write)


def _unwrap(
    response: httpx.Response,
    path: str,
    started: float,
    *,
    write: bool = False,
) -> Any:
    """按状态码把响应收成 data，或抛一段给模型看的 JSON。

    顺序不能换：401 先于 5xx，因为登录无效时写确定没发生。
    5xx 和 3xx 在写路径上都是结果未知；4xx 才是后端明确拒绝。
    """
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    kind = "write" if write else "read"

    # 401 读和写同一句。凭证无效，请求在业务层就被挡住了。
    if response.status_code == 401:
        logger.info("upstream 401 path=%s elapsed_ms=%s", path, elapsed_ms)
        raise ToolError(AUTH_EXPIRED)

    # 上游 5xx：读可以说不可用再查一次。写可能已经提交，不能当成确定失败。
    if response.status_code >= 500:
        logger.warning(
            "upstream %s 5xx path=%s status=%s elapsed_ms=%s",
            kind,
            path,
            response.status_code,
            elapsed_ms,
        )
        if write:
            raise ToolError(WRITE_RESULT_UNKNOWN)
        raise ToolError(UPSTREAM_UNAVAILABLE)

    # 3xx 不是本层要跟的跳转。写的话同样不知道最终有没有落库。
    if 300 <= response.status_code < 400:
        if write:
            raise ToolError(WRITE_RESULT_UNKNOWN)
        raise ToolError(BAD_RESPONSE)

    # 剩下的非 200 主要是 4xx。写失败已经确定，文案用后端 message，不用结果未知。
    if response.status_code != 200:
        logger.warning(
            "upstream http path=%s status=%s elapsed_ms=%s",
            path,
            response.status_code,
            elapsed_ms,
        )
        if write:
            payload = _json_or_none(response)
            raise ToolError(_business_error(_message(payload), _reason(payload)))
        raise ToolError(BUSINESS_ERROR_HTTP)

    try:
        payload = response.json()
    except ValueError as exc:
        # HTTP 200 但不是 JSON。读是响应坏了；写则成功与否对不上，仍是结果未知。
        logger.warning("upstream bad json path=%s elapsed_ms=%s", path, elapsed_ms)
        if write:
            raise ToolError(WRITE_RESULT_UNKNOWN) from exc
        raise ToolError(BAD_RESPONSE) from exc

    # 数组、字符串都不是本项目的信封。写路径同样不能据此断定没写成。
    if not isinstance(payload, dict):
        if write:
            raise ToolError(WRITE_RESULT_UNKNOWN)
        raise ToolError(BAD_RESPONSE)
    if payload.get("code") != 200:
        # HTTP 200 且信封 code 不是 200：后端明确拒绝，写没有发生。
        # 默认 BusinessException 的 code 就是 500，不能当成上面的上游 5xx。
        logger.info(
            "upstream business code path=%s code=%s elapsed_ms=%s",
            path,
            payload.get("code"),
            elapsed_ms,
        )
        if write:
            raise ToolError(_business_error(_message(payload), _reason(payload)))
        # 读失败里，知识库不可用单独转发，其余都是「业务查询未成功」。
        data = payload.get("data")
        reason_code = data.get("reason_code") if isinstance(data, dict) else None
        if reason_code in FORWARDED_REASON_CODES:
            raise ToolError(FORWARDED_REASON_CODES[reason_code])
        raise ToolError(BUSINESS_ERROR)

    logger.info(
        "upstream %s ok path=%s status=%s elapsed_ms=%s",
        kind,
        path,
        response.status_code,
        elapsed_ms,
    )
    # 成功只把信封里的 data 交回去。code、message 不进工具结果。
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
    headers: dict[str, str] | None = None,
    write: bool = False,
) -> Any:
    """POST 业务 FastAPI。默认保持只读语义，写工具显式传 write=True。

    知识库检索也是 POST，但不写库，所以默认 write=False，失败仍是 UPSTREAM_UNAVAILABLE。
    """
    return await _send(
        "POST",
        path,
        json_body=json_body,
        auth=auth,
        headers=headers,
        write=write,
    )


async def api_put(
    path: str,
    json_body: dict[str, Any] | None = None,
    *,
    auth: str,
    headers: dict[str, str] | None = None,
) -> Any:
    """PUT 业务 FastAPI。本项目里 PUT 只有写操作，固定 write=True，调用方不能改回读语义。"""
    return await _send(
        "PUT",
        path,
        json_body=json_body,
        auth=auth,
        headers=headers,
        write=True,
    )
