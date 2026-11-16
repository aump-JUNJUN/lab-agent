"""Spike 3 server: forward Authorization to fake business API."""

from __future__ import annotations

import httpx
from fastmcp import Context, FastMCP
from fastmcp.exceptions import ToolError

mcp = FastMCP("spike-jwt")


@mcp.tool()
async def echo_via_api(ctx: Context) -> str:
    """把 Authorization 转发给业务 API，并返回业务 API 看到的值。"""
    req = ctx.request_context.request
    auth = req.headers.get("authorization") if req else None
    if not auth:
        raise ToolError("NO_AUTH")

    async with httpx.AsyncClient(timeout=5) as client:
        response = await client.get(
            "http://127.0.0.1:18000/whoami",
            headers={"Authorization": auth},
        )
        response.raise_for_status()
        return response.json()["authorization"]


if __name__ == "__main__":
    mcp.run(transport="sse", host="127.0.0.1", port=19101)
