"""工具名契约。loader 和 main_agent 共用，避免互相 import。"""

from __future__ import annotations

# 公共/派生只读：知识库在内，共 8 个，只进 lab-analyst。
PUBLIC_READ_TOOLS = frozenset(
    {
        "lab_list",
        "lab_get_today",
        "lab_get_detail",
        "lab_get_open_status",
        "lab_get_weekly_schedule",
        "equipment_list",
        "reservation_check_availability",
        "search_lab_docs",
    }
)
# 私有只读：只进 personal-analyst。身份由 JWT 透传，工具不接收 user_id。
PRIVATE_READ_TOOLS = frozenset(
    {
        "training_list_mine",
        "reservation_list_mine",
        "reservation_no_show_status",
    }
)
ALLOWED_READ_TOOLS = PUBLIC_READ_TOOLS | PRIVATE_READ_TOOLS
# L1.4 不再延后工具。留空集合，避免旧导入报错。
DEFERRED_READ_TOOLS = frozenset()

WRITE_TOOLS = frozenset(
    {
        "reservation_create",
        "reservation_cancel",
        "reservation_check_in",
        "reservation_check_out",
    }
)
# P1 本地 HITL 工具本层不做。
HITL_TOOLS = frozenset()
ALLOWED_WRITE_TOOLS = WRITE_TOOLS | HITL_TOOLS
# MCP 已知全集：11 个只读 + 4 个写。这之外的名字一律 fail closed。
KNOWN_MCP_TOOLS = ALLOWED_READ_TOOLS | DEFERRED_READ_TOOLS | WRITE_TOOLS

# clerk：4 个写 + 写前核对用的 8 个只读。不挂知识库和周作息。
CLERK_TOOLS = frozenset(
    {
        *WRITE_TOOLS,
        "reservation_check_availability",
        "reservation_list_mine",
        "reservation_no_show_status",
        "training_list_mine",
        "lab_list",
        "lab_get_detail",
        "lab_get_open_status",
        "equipment_list",
    }
)

READONLY_SUBAGENT_TOOLS = {
    "lab-analyst": PUBLIC_READ_TOOLS,
    "personal-analyst": PRIVATE_READ_TOOLS,
}
WRITE_SUBAGENT_TOOLS = {
    **READONLY_SUBAGENT_TOOLS,
    "reservation-clerk": CLERK_TOOLS,
}
