"""Spike 2 server: FastMCP echo_auth reads Authorization header."""

from __future__ import annotations

from fastmcp import Context, FastMCP

mcp = FastMCP("spike-header")


@mcp.tool()
async def echo_auth(ctx: Context) -> str:
    """返回请求头里的 Authorization。"""
    req = ctx.request_context.request
    if req is None:
        return "NO_REQUEST"
    return req.headers.get("authorization", "NO_AUTH")


if __name__ == "__main__":
    mcp.run(transport="sse", host="127.0.0.1", port=19100)
