"""L2.4 工具契约常量。"""

from harness_engineering.agent.tool_contract import (
    ALLOWED_READ_TOOLS,
    CLERK_TOOLS,
    HITL_TOOLS,
    KNOWN_MCP_TOOLS,
    WRITE_TOOLS,
)


def test_tool_contract_counts():
    assert len(KNOWN_MCP_TOOLS) == 15
    assert len(WRITE_TOOLS) == 4
    assert len(ALLOWED_READ_TOOLS) == 11
    assert len(CLERK_TOOLS) == 12
    assert HITL_TOOLS == frozenset()
    assert WRITE_TOOLS <= CLERK_TOOLS
    assert CLERK_TOOLS <= KNOWN_MCP_TOOLS
    assert "search_lab_docs" not in CLERK_TOOLS
    assert "user_id" not in " ".join(WRITE_TOOLS)
