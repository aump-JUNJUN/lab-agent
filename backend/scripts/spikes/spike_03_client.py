"""Spike 3 client: JWT reaches fake business API via MCP."""

from __future__ import annotations

import asyncio

from langchain_mcp_adapters.client import MultiServerMCPClient


async def _call(headers: dict[str, str] | None) -> str:
    cfg: dict = {
        "url": "http://127.0.0.1:19101/sse",
        "transport": "sse",
    }
    if headers is not None:
        cfg["headers"] = headers
    client = MultiServerMCPClient({"spike": cfg})
    tools = await client.get_tools()
    if not tools:
        raise RuntimeError("no tools")
    result = await tools[0].ainvoke({})
    return str(result)


async def main() -> int:
    print("=== Spike 3: JWT passthrough to business API ===")
    ok = await _call({"Authorization": "Bearer spike-token-123"})
    print("WITH_HEADER", ok)
    if "Bearer spike-token-123" not in ok:
        print("FAIL: business API did not receive Authorization")
        return 1

    try:
        bare = await _call(None)
        print("WITHOUT_HEADER", bare)
        if "NO_AUTH" not in bare and "Error" not in bare and "error" not in bare.lower():
            print("FAIL: missing header did not error clearly")
            return 1
    except Exception as exc:  # noqa: BLE001
        print("WITHOUT_HEADER_ERROR", f"{exc.__class__.__name__}: {exc}")

    print("PASS: Authorization forwarded to business API")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: {exc.__class__.__name__}: {exc}")
        raise SystemExit(1) from exc
