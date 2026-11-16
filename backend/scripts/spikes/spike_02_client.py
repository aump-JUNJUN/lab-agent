"""Spike 2 client: MultiServerMCPClient sends Authorization header."""

from __future__ import annotations

import asyncio
import sys

from langchain_mcp_adapters.client import MultiServerMCPClient


async def main() -> int:
    print("=== Spike 2: FastMCP reads Authorization ===")
    client = MultiServerMCPClient(
        {
            "spike": {
                "url": "http://127.0.0.1:19100/sse",
                "transport": "sse",
                "headers": {"Authorization": "Bearer spike-token-123"},
            }
        }
    )
    tools = await client.get_tools()
    print("TOOLS", [t.name for t in tools])
    if not tools:
        print("FAIL: no tools returned")
        return 1
    result = await tools[0].ainvoke({})
    print("RESULT", result)
    text = str(result)
    if "Bearer spike-token-123" not in text:
        print("FAIL: Authorization not visible to FastMCP")
        return 1
    print("PASS: FastMCP received Authorization")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: {exc.__class__.__name__}: {exc}")
        raise SystemExit(1) from exc
