"""设备列表工具。"""

from __future__ import annotations

import asyncio
import inspect
import json

import pytest
from fastmcp.exceptions import ToolError

from harness_engineering.mcp_server.tools import equipment_tools


class _FakeContext:
    def __init__(self):
        self.request_context = type(
            "Ctx",
            (),
            {"request": type("Req", (), {"headers": {"authorization": "Bearer tok"}})()},
        )()


def _run(coro):
    return asyncio.run(coro)


def test_signature_has_no_identity_fields():
    params = inspect.signature(equipment_tools.equipment_list).parameters
    assert {"user_id", "username", "owner_id", "role"}.isdisjoint(params)


def test_equipment_list_clamps_and_projects(monkeypatch):
    captured = {}

    async def fake_api_get(path, params=None, *, auth):
        captured["params"] = params
        return {
            "total": 1,
            "list": [
                {
                    "id": 11,
                    "lab_id": 1,
                    "lab_name": "化学实验室",
                    "name": "离心机",
                    "description": "注" * 220,
                    "img": "/uploads/x.png",
                    "spec": "4000rpm",
                    "quantity": 2,
                    "status": 1,
                    "require_training": 1,
                    "user_id": 9,
                }
            ],
        }

    monkeypatch.setattr(equipment_tools, "api_get", fake_api_get)
    payload = json.loads(
        _run(
            equipment_tools.equipment_list(
                _FakeContext(),
                lab_id=1,
                keywords="  离心  ",
                page=0,
                page_size=99,
            )
        )
    )
    assert captured["params"]["page"] == 1
    assert captured["params"]["page_size"] == 50
    assert captured["params"]["keywords"] == "离心"
    item = payload["items"][0]
    assert len(item["description"]) == 200
    assert item["require_training"] is True
    assert "img" not in item
    assert "user_id" not in item


def test_equipment_list_rejects_bad_lab_id(monkeypatch):
    async def fake_api_get(*args, **kwargs):
        raise AssertionError("should not call")

    monkeypatch.setattr(equipment_tools, "api_get", fake_api_get)
    with pytest.raises(ToolError) as exc:
        _run(equipment_tools.equipment_list(_FakeContext(), lab_id=0))
    assert "INVALID_ARGUMENT" in str(exc.value)
