"""把图 state 的 phase / todos 收成前端 SSE dict。无 I/O。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

PHASE_LABELS = {
    "planning": "规划中",
    "executing": "执行中",
    "reviewing": "审查中",
    "result": "已完成",
}

_TODO_STATUS = frozenset({"pending", "in_progress", "completed", "cancelled"})


def namespace_is_subgraph(namespace: Any) -> bool:
    """主图 namespace 为空；子 Agent 的 namespace 非空。"""
    if namespace is None or namespace == "" or namespace == () or namespace == []:
        return False
    if isinstance(namespace, (tuple, list, str)):
        return len(namespace) > 0
    return True


def unpack_stream_item(item: Any) -> tuple[Any, str, Any]:
    """把 astream 的一项收成 (namespace, mode, chunk)。

    subgraphs=True 且多种 stream_mode 时通常是三元组。
    只有一种模式时可能是 (mode, chunk)。
    """
    if isinstance(item, tuple):
        if len(item) == 3:
            return item[0], str(item[1]), item[2]
        if len(item) == 2:
            first, second = item
            if isinstance(first, str):
                return (), first, second
            return first, "values", second
    return (), "values", item


@dataclass
class HarnessCursor:
    last_phase: str | None = None
    last_todos_sig: str | None = None


def _todo_status(raw: Any) -> str:
    status = str(raw or "pending")
    if status == "complete":
        status = "completed"
    if status not in _TODO_STATUS:
        return "pending"
    return status


def normalize_todos(raw: Any) -> list[dict]:
    """整理成 {id, content, status}。空 content 丢掉，按下标重编号。"""
    if not isinstance(raw, list):
        return []
    items: list[dict] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        content = str(entry.get("content") or "").strip()
        if not content:
            continue
        items.append(
            {
                "id": f"todo-{len(items)}",
                "content": content,
                "status": _todo_status(entry.get("status")),
            }
        )
    return items


def frames_from_values(chunk: Any, cursor: HarnessCursor) -> list[dict]:
    """状态有变化才产出 phase / todo_update。空待办不推。"""
    if not isinstance(chunk, dict):
        return []
    frames: list[dict] = []
    phase = chunk.get("phase")
    if isinstance(phase, str) and phase in PHASE_LABELS and phase != cursor.last_phase:
        cursor.last_phase = phase
        frames.append(
            {"type": "phase", "phase": phase, "label": PHASE_LABELS[phase]}
        )

    if "todos" in chunk and chunk.get("todos") is not None:
        todos = normalize_todos(chunk.get("todos"))
        signature = json.dumps(todos, ensure_ascii=False, sort_keys=True)
        if signature != cursor.last_todos_sig:
            cursor.last_todos_sig = signature
            if todos:
                frames.append(
                    {
                        "type": "todo_update",
                        "phase": cursor.last_phase or "planning",
                        "todos": todos,
                    }
                )
    return frames
