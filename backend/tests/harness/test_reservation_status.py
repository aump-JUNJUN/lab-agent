"""预约状态文案：8 个状态和未知状态兜底。"""

from app.services.reservation_status import (
    STATUS_NEXT_ACTION,
    STATUS_TEXT,
    next_action,
    status_text,
)


def test_eight_statuses_have_matching_copy():
    assert set(STATUS_TEXT) == set(STATUS_NEXT_ACTION) == set(range(8))
    assert status_text(0) == "待审核"
    assert "可取消" in next_action(0)
    assert status_text(1) == "已通过"
    assert "签到" in next_action(1)
    assert status_text(7) == "爽约"
    assert "限制" in next_action(7)


def test_unknown_status_uses_fallback():
    assert status_text(99) == "未知状态"
    assert next_action(99) == "请联系管理员确认"
