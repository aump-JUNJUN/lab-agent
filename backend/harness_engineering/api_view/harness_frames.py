"""把图 state 的 phase / todos 收成前端 SSE dict。无 I/O。

在整条链上的位置：

  astream(..., stream_mode=["messages", "values"], subgraphs=True)
        ↓
  adapt_graph_stream 拆出 mode=="values" 的主图 chunk
        ↓
  本文件 frames_from_values → {type: phase|todo_update, ...}
        ↓
  再经 ai.py 包成 SSE

本文件只做「状态帧」：阶段条、待办列表。token / tool_* / done 仍在
stream_adapter。不读 checkpoint、不连库；游标由调用方用 baseline 播种。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

# 图里 phase 字段 → 前端步骤条文案。不在这张表里的 phase 直接丢掉，避免脏值进 SSE。
PHASE_LABELS = {
    "planning": "规划中",
    "executing": "执行中",
    "reviewing": "审查中",
    "result": "已完成",
}

# 前端待办 status 白名单。模型偶发写出 complete 等别名，先在 _todo_status 归一。
_TODO_STATUS = frozenset({"pending", "in_progress", "completed", "cancelled"})


def namespace_is_subgraph(namespace: Any) -> bool:
    """主图 namespace 为空；子 Agent 的 namespace 非空。

    LangGraph subgraphs=True 时，子图事件带着非空 namespace（常是 tuple/list）。
    主图的 phase / todos / 正文只认空 namespace，避免子 Agent 把主阶段打乱。
    """
    if namespace is None or namespace == "" or namespace == () or namespace == []:
        return False
    if isinstance(namespace, (tuple, list, str)):
        return len(namespace) > 0
    return True


def unpack_stream_item(item: Any) -> tuple[Any, str, Any]:
    """
    把 astream 的一项收成 (namespace, mode, chunk)。

    subgraphs=True 且多种 stream_mode 时通常是三元组 (ns, mode, data)。
    只有一种模式时可能是 (mode, chunk) 或 (namespace, chunk)；
    后者不好区分时按 values 兜底，让上层至少能当状态帧试一次。
    """
    if isinstance(item, tuple):
        if len(item) == 3:
            return item[0], str(item[1]), item[2]
        if len(item) == 2:
            first, second = item
            # 第一个是字符串 → 当成 mode（无 namespace 的双元组）
            if isinstance(first, str):
                return (), first, second
            # 否则当成 namespace，mode 默认 values
            return first, "values", second
    return (), "values", item


@dataclass
class HarnessCursor:
    """本轮 SSE 里已经推过的 phase / todos 游标。

    adapt_graph_stream 用 baseline 播种：上一轮结束时的 phase、todos 签名。
    values 流开头常会先回放旧状态；游标相同就不重发，前端不会闪一下旧阶段。
    """

    last_phase: str | None = None
    last_todos_sig: str | None = None


def _todo_status(raw: Any) -> str:
    """把各种写法收成白名单里的一种；认不出就 pending。"""
    status = str(raw or "pending")
    # 个别模型/工具写 complete，前端协议要 completed
    if status == "complete":
        status = "completed"
    if status not in _TODO_STATUS:
        return "pending"
    return status


def todos_signature(raw: Any) -> str | None:
    """待办的稳定签名。baseline 用它播种游标，旧待办不在新一轮重发。

    空列表 → None，和「还没有待办」同一语义，避免空串和空列表各算一版。
    """
    todos = normalize_todos(raw)
    if not todos:
        return None
    return json.dumps(todos, ensure_ascii=False, sort_keys=True)


def normalize_todos(raw: Any) -> list[dict]:
    """整理成 {id, content, status}。空 content 丢掉，按下标重编号。

    不沿用模型给的 id：不同轮次、不同工具写出的 id 形状不一，
    前端只关心顺序和文案，重编号更稳。
    """
    if not isinstance(raw, (list, tuple)):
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
    """状态有变化才产出 phase / todo_update。空待办不推。

    调用方只应传入主图 values chunk（子图已在 adapt 里 continue 掉）。
    同一轮里多次 values 只在 phase 或 todos 真变了才追加帧；
    cursor 就地更新，供后续 chunk 比较。
    """
    if not isinstance(chunk, dict):
        return []
    frames: list[dict] = []
    phase = chunk.get("phase")
    if isinstance(phase, str) and phase in PHASE_LABELS and phase != cursor.last_phase:
        cursor.last_phase = phase
        frames.append(
            {"type": "phase", "phase": phase, "label": PHASE_LABELS[phase]}
        )

    # 键存在且非 None 才处理：缺键表示本拍没带 todos，别用空列表把游标冲掉。
    if "todos" in chunk and chunk.get("todos") is not None:
        todos = normalize_todos(chunk.get("todos"))
        signature = json.dumps(todos, ensure_ascii=False, sort_keys=True)
        if signature != cursor.last_todos_sig:
            cursor.last_todos_sig = signature
            # 清空待办只更新游标，不推空 todo_update，避免前端闪一条空清单。
            if todos:
                frames.append(
                    {
                        "type": "todo_update",
                        "phase": cursor.last_phase or "planning",
                        "todos": todos,
                    }
                )
    return frames
