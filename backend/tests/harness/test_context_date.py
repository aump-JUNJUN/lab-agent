"""LabContext 的服务器日期：必填、格式校验、星期由日期派生。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from harness_engineering.agent.schema import LabContext


def _ctx(**overrides) -> LabContext:
    data = {
        "user_id": 1,
        "username": "student1",
        "name": "同学甲",
        "role": "student",
        "today": "2026-11-19",
    }
    data.update(overrides)
    return LabContext(**data)


def test_today_required():
    with pytest.raises(ValidationError):
        LabContext(user_id=1, username="s", name="s", role="student")


def test_today_rejects_bad_format():
    with pytest.raises(ValidationError):
        _ctx(today="2026/11/19")
    with pytest.raises(ValidationError):
        _ctx(today="2026-11-19 ")


def test_weekday_derived_from_today():
    # 2026-11-19 是周四；星期不从外部传入，避免和日期对不上。
    ctx = _ctx()
    assert ctx.weekday == 4
    assert ctx.weekday_text == "周四"
    monday = _ctx(today="2026-11-23")
    assert monday.weekday == 1
    assert monday.weekday_text == "周一"
