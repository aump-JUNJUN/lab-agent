"""评测进程只读 LangGraph checkpoint，给 delegation / args / order 用。

产品侧不改。主图 messages 走 writes 表的 delta；子图走 checkpoints 表
tools:* namespace 的最新一条 channel_values.messages。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import msgpack

from app.config import BASE_DIR, settings


def default_path() -> Path:
    """相对路径相对 backend/，和 checkpointer._resolve_path 一致。"""
    raw = Path(settings.LAB_AGENT_CHECKPOINTER_PATH)
    return raw if raw.is_absolute() else BASE_DIR / raw


def call_key(call: dict) -> str:
    """去重键。有 call_id 用它；没有就退回 graph/name/seq。"""
    call_id = str(call.get("call_id") or "")
    if call_id:
        return call_id
    return f"{call.get('graph')}|{call.get('name')}|{call.get('seq')}"


def _ext_hook(code: int, data: bytes):
    if code == 5:
        return ("lc", data)
    return msgpack.ExtType(code, data)


def decode_blob(raw: Any, kind: str | None) -> Any:
    if kind == "json":
        if isinstance(raw, (bytes, bytearray)):
            return json.loads(raw.decode("utf-8"))
        return json.loads(raw)
    if isinstance(raw, memoryview):
        raw = raw.tobytes()
    return msgpack.unpackb(raw, raw=False, strict_map_key=False, ext_hook=_ext_hook)


def _type_from_class(class_name: str) -> str:
    text = str(class_name or "")
    if "AIMessage" in text:
        return "ai"
    if "ToolMessage" in text:
        return "tool"
    if "HumanMessage" in text:
        return "human"
    if "SystemMessage" in text:
        return "system"
    return ""


def message_fields(obj: Any) -> dict | None:
    """解开 LangChain ext type 5，取出字段字典。"""
    if isinstance(obj, tuple) and obj and obj[0] == "lc":
        payload = msgpack.unpackb(obj[1], raw=False, strict_map_key=False, ext_hook=_ext_hook)
        if isinstance(payload, (list, tuple)):
            class_name = payload[1] if len(payload) > 1 else ""
            fields = None
            if len(payload) > 2 and isinstance(payload[2], dict):
                fields = dict(payload[2])
            else:
                found = next((item for item in payload if isinstance(item, dict)), None)
                fields = dict(found) if isinstance(found, dict) else None
            if fields is None:
                return None
            if not fields.get("type"):
                inferred = _type_from_class(str(class_name))
                if inferred:
                    fields["type"] = inferred
            return fields
        return payload if isinstance(payload, dict) else None
    return obj if isinstance(obj, dict) else None


def _as_message_list(decoded: Any) -> list[Any]:
    if decoded is None:
        return []
    if isinstance(decoded, list):
        return decoded
    return [decoded]


def _normalize_message(raw: Any) -> dict | None:
    fields = message_fields(raw)
    if not isinstance(fields, dict):
        return None
    msg_type = str(fields.get("type") or "")
    if not msg_type:
        return None
    return {
        "type": msg_type,
        "name": fields.get("name") or "",
        "content": fields.get("content"),
        "tool_calls": fields.get("tool_calls") or [],
    }


def agent_name(messages: list[dict]) -> str:
    for message in reversed(messages):
        if message.get("type") == "ai" and message.get("name"):
            return str(message["name"])
    return ""


def _tool_calls_of(message: dict) -> list[dict]:
    calls = message.get("tool_calls") or []
    return [call for call in calls if isinstance(call, dict) and call.get("name")]


class CheckpointReader:
    """只读打开 checkpoint sqlite。SELECT only。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._conn: sqlite3.Connection | None = None
        self._open()

    def _open(self) -> None:
        if not self.path.exists():
            raise FileNotFoundError(f"checkpoint 库不存在：{self.path}")
        try:
            uri = self.path.resolve().as_uri()
            self._conn = sqlite3.connect(f"file:{uri}?mode=ro", uri=True, timeout=5)
        except sqlite3.Error:
            self._conn = sqlite3.connect(str(self.path), timeout=5)
            try:
                self._conn.execute("PRAGMA query_only = ON")
            except sqlite3.Error:
                pass

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> "CheckpointReader":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("checkpoint 连接已关闭")
        return self._conn

    def latest_token(self, key: str) -> tuple[int, int]:
        """这一条 thread 的水位。必须 WHERE thread_id，不能用整表 MAX(rowid)。"""
        row = self._db().execute(
            """
            SELECT
              (SELECT COALESCE(MAX(rowid), 0) FROM checkpoints WHERE thread_id = ?),
              (SELECT COALESCE(MAX(rowid), 0) FROM writes WHERE thread_id = ?)
            """,
            (key, key),
        ).fetchone()
        return (int(row[0] or 0), int(row[1] or 0))

    def snapshot(self, key: str) -> dict:
        try:
            return self._snapshot(key)
        except Exception as exc:  # noqa: BLE001 - 读失败统一变成 ok=false
            return {
                "ok": False,
                "error": f"checkpoint 解析失败：{exc}",
                "delegations": [],
                "calls": [],
                "order": [],
            }

    def _snapshot(self, key: str) -> dict:
        main_messages, main_calls = self._main_calls(key)
        if not main_messages:
            return {
                "ok": False,
                "error": "主图 writes 没有 messages",
                "delegations": [],
                "calls": [],
                "order": [],
            }

        sub_calls, sub_error = self._subgraph_calls(key)
        if sub_error:
            return {
                "ok": False,
                "error": sub_error,
                "delegations": [],
                "calls": [],
                "order": [],
            }

        merged: list[dict] = []
        seen: set[str] = set()
        for call in main_calls + sub_calls:
            key_id = call_key(call)
            if key_id in seen:
                continue
            seen.add(key_id)
            merged.append(call)

        delegations: list[str] = []
        for call in merged:
            if call.get("name") != "task" or call.get("graph") != "main":
                continue
            args = call.get("args") if isinstance(call.get("args"), dict) else {}
            name = args.get("subagent_type")
            if name and name not in delegations:
                delegations.append(str(name))

        return {
            "ok": True,
            "error": None,
            "delegations": delegations,
            "calls": merged,
            "order": [call["name"] for call in merged],
        }

    def _main_calls(self, key: str) -> tuple[list[dict], list[dict]]:
        rows = self._db().execute(
            """
            SELECT rowid, checkpoint_id, idx, value, type
            FROM writes
            WHERE thread_id = ? AND checkpoint_ns = '' AND channel = 'messages'
            ORDER BY rowid, idx
            """,
            (key,),
        ).fetchall()
        messages: list[dict] = []
        calls: list[dict] = []
        msg_index = 0
        for rowid, checkpoint_id, _idx, value, kind in rows:
            decoded = decode_blob(value, kind)
            for raw in _as_message_list(decoded):
                message = _normalize_message(raw)
                if message is None:
                    continue
                messages.append(message)
                if message.get("type") != "ai":
                    msg_index += 1
                    continue
                for call_index, call in enumerate(_tool_calls_of(message)):
                    args = call.get("args")
                    if not isinstance(args, dict):
                        args = _as_args_dict(args)
                    calls.append(
                        {
                            "graph": "main",
                            "name": str(call.get("name") or ""),
                            "args": args if isinstance(args, dict) else {},
                            "call_id": str(call.get("id") or ""),
                            "checkpoint_id": str(checkpoint_id or ""),
                            "rowid": int(rowid),
                            "seq": msg_index * 100 + call_index,
                        }
                    )
                msg_index += 1
        return messages, calls

    def _subgraph_calls(self, key: str) -> tuple[list[dict], str | None]:
        namespaces = self._db().execute(
            """
            SELECT checkpoint_ns, MIN(rowid) AS first_row
            FROM checkpoints
            WHERE thread_id = ? AND checkpoint_ns LIKE 'tools:%'
            GROUP BY checkpoint_ns
            ORDER BY first_row
            """,
            (key,),
        ).fetchall()
        calls: list[dict] = []
        for ns, first_row in namespaces:
            row = self._db().execute(
                """
                SELECT rowid, checkpoint_id, checkpoint, type
                FROM checkpoints
                WHERE thread_id = ? AND checkpoint_ns = ?
                ORDER BY rowid DESC
                LIMIT 1
                """,
                (key, ns),
            ).fetchone()
            if row is None:
                continue
            rowid, checkpoint_id, blob, kind = row
            decoded = decode_blob(blob, kind)
            channel_values = {}
            if isinstance(decoded, dict):
                channel_values = decoded.get("channel_values") or {}
            raw_messages = channel_values.get("messages") or []
            messages = []
            for raw in _as_message_list(raw_messages):
                message = _normalize_message(raw)
                if message is not None:
                    messages.append(message)
            graph = agent_name(messages)
            if not graph:
                return [], f"namespace {ns} 找不到子 agent 名"
            for msg_index, message in enumerate(messages):
                if message.get("type") != "ai":
                    continue
                for call_index, call in enumerate(_tool_calls_of(message)):
                    args = call.get("args")
                    if not isinstance(args, dict):
                        args = _as_args_dict(args)
                    calls.append(
                        {
                            "graph": graph,
                            "name": str(call.get("name") or ""),
                            "args": args if isinstance(args, dict) else {},
                            "call_id": str(call.get("id") or ""),
                            "checkpoint_id": str(checkpoint_id or ""),
                            "rowid": int(first_row or rowid),
                            "seq": msg_index * 100 + call_index,
                        }
                    )
        return calls, None


def _as_args_dict(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if raw is None:
        return {}
    text = str(raw).strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}
