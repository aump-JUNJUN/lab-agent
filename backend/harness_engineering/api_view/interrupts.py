"""把 LangGraph 的 __interrupt__ 收成 SSE 能用的确认帧，并把 approve/reject 译回 Command。

在整条链上的位置：

  values 流里的 __interrupt__ / saver.pending_writes
        ↓
  normalize_interrupts / load_pending_interrupt   ← 本文件
        ↓
  SSE interrupt 帧  或  Command(resume=...)

谁在用：
- stream_adapter：流里认出暂停 → to_frame()；恢复时 to_langgraph_resume()
- ai.py /state 与预检：load_pending_interrupt() 读「还有没有待确认」

约定：
- 协议只允许 approve / reject。edit 能出现在请求模型里，这里不翻译成会立刻执行的恢复。
- 前端帧不带 interrupt_id、原始 args、框架 description；只留类型、摘要、允许的决定。
- 摘要优先用模型已经写好的核对文案；没有再按工具参数拼；再不济给一句通用确认。
- 不把 JWT / Bearer / 控制字符带出接口。


load_pending_interrupt / parse_checkpoint_ts / 过期判断：直接读存档里的 pending interrupt（/state、预检）
interrupt_items_from_chunk / fresh_interrupts / normalize_interrupts：流式 values 里的 __interrupt__（这一轮 astream 刚停住时）
to_langgraph_resume：把前端的 approve/reject 译成 Command，让图从断点继续
synthesize_summary / clean_summary / to_frame：把中断收成前端能看的确认信息
write_fallback_text：批准之后写工具有结果、模型没说话时的兜底文案（沾恢复结果，不完全是读 checkpoint）
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Any, Literal

from app.schemas.ai import ResumeDecision
from harness_engineering.agent.tool_contract import WRITE_TOOLS

Decision = Literal["approve", "reject"]
# 服务端对外只认这两种。框架 review_configs 里若带 edit，这里直接滤掉。
_SERVER_ALLOWED = frozenset({"approve", "reject"})
_SUMMARY_MAX = 800
_JWT = re.compile(r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+")
_BEARER = re.compile(r"Bearer\s+[A-Za-z0-9._\-]+", re.I)
_PURPOSE = {
    "class": "上课",
    "graduation": "毕业设计",
    "research": "科研",
    "personal": "个人",
}
# 创建预约摘要的字段顺序。缺省值不展示，避免编造「备注」。
_CREATE_FIELDS = (
    ("lab_id", "实验室 ID"),
    ("date", "日期"),
    ("start_time", "开始"),
    ("end_time", "结束"),
    ("people_count", "人数"),
    ("purpose", "用途"),
    ("course", "课程/课题"),
    ("remark", "备注"),
)


@dataclass(frozen=True)
class NormalizedInterrupt:
    """一次暂停的内部形态。

    stream_adapter / ai.py 预检 / /state 都吃这份，不直接啃框架原始 payload。
    ai.py 里的 pending 变量，指的就是这一份（或 None）。
    """

    # 框架 Interrupt.id。父图和子图可能各推一帧，但 id 相同；恢复 per_call 时要用。
    interrupt_id: str
    # batched：一份 payload 里多个 action_requests（主路径）
    # per_call：按 interrupt_id 单独批（备选形状）
    # unknown：认不出结构，失败关闭，只许 reject
    mode: Literal["batched", "per_call", "unknown"]
    # 单写工具用工具名；多个动作用 "multiple"；认不出用 "unknown"
    interrupt_type: str
    action_names: tuple[str, ...]
    action_count: int
    allowed_decisions: tuple[Decision, ...]
    summary: str
    # True 表示摘要是按 args 拼的或通用兜底，不是模型原文
    summary_synthesized: bool
    missing_fields: tuple[str, ...] = ()
    # 来自 checkpoint.ts；没有则 interrupt_expired 一律当过期
    created_at: datetime | None = None
    # 内部留着拼摘要 / 调试；to_frame() 不对外暴露
    args: tuple[dict, ...] = ()

    def to_frame(self) -> dict:
        """给前端的 interrupt 帧。故意不带 interrupt_id / mode / args。"""
        frame = {
            "type": "interrupt",
            "interrupt_type": self.interrupt_type,
            "summary": self.summary,
            "allowed_decisions": list(self.allowed_decisions),
        }
        if self.missing_fields:
            frame["missing_fields"] = list(self.missing_fields)
        return frame


def _as_value(item: Any) -> Any:
    """Interrupt 对象取 .value；已经是 dict 就原样返回。"""
    if hasattr(item, "value"):
        return getattr(item, "value")
    return item


def _as_id(item: Any) -> str:
    """父图和子图可能各自吐一帧，但 id 相同；靠这个去重。"""
    return str(getattr(item, "id", "") or "")


def flatten_interrupt_value(value: Any) -> list[Any]:
    """把嵌套的 tuple/list 摊平。

    values 流里的 __interrupt__ 和 saver.pending_writes 里的值形状不完全一样，
    先摊平再交给 normalize，避免漏掉内层 Interrupt。
    """
    if value is None:
        return []
    if isinstance(value, (tuple, list)) and value and not isinstance(value[0], (str, int)):
        out: list[Any] = []
        for piece in value:
            out.extend(flatten_interrupt_value(piece))
        return out
    return [value]


def interrupt_items_from_chunk(chunk: dict) -> list[Any]:
    """从 values chunk 里抽出 __interrupt__ 条目。没有就空列表。"""
    raw = chunk.get("__interrupt__")
    if raw is None:
        return []
    return flatten_interrupt_value(raw)


def fresh_interrupts(items: list[Any], seen: set[str]) -> list[Any]:
    """同一 Interrupt.id 只认第一次。

    astream(subgraphs=True) 时，主图 namespace () 和子图 tools:<id> 常会各推一次；
    不按 id 去重就会重复发 interrupt 帧。
    """
    fresh = []
    for item in items:
        iid = _as_id(item)
        if iid:
            if iid in seen:
                continue
            seen.add(iid)
        fresh.append(item)
    return fresh


def _short(value: Any, limit: int = 40) -> str:
    """摘要里单个字段的短展示，超长加省略号。"""
    text = str(value).strip()
    if len(text) > limit:
        return text[:limit] + "…"
    return text


def _items_preview(items: Any) -> str:
    """设备列表缩成一行。最多展示 5 项。"""
    if not isinstance(items, list):
        return _short(items)
    shown = []
    for item in items[:5]:
        if isinstance(item, dict):
            eid = item.get("equipment_id", "")
            qty = item.get("quantity", 1)
            shown.append(f"{eid}×{qty}")
        else:
            shown.append(_short(item))
    text = "、".join(shown)
    if len(items) > 5:
        text += f" 等 {len(items)} 项"
    return text


def synthesize_summary(name: str, args: dict) -> str:
    """模型没写出核对文案时，按白名单参数拼摘要。

    只展示 args 里真正有的字段，不编造空的「备注/课程」。
    不认识的工具名返回空串，交给上层用通用确认句。
    """
    if name == "reservation_create":
        lines = ["请核对预约信息："]
        for key, label in _CREATE_FIELDS:
            value = args.get(key)
            if value in (None, "", []):
                continue
            if key == "purpose":
                value = _PURPOSE.get(str(value), str(value))
            lines.append(f"- {label}：{_short(value)}")
        items = args.get("items")
        if items:
            lines.append(f"- 设备：{_items_preview(items)}")
        lines.append("确认办理吗？")
        return "\n".join(lines)
    if name in {"reservation_cancel", "reservation_check_in", "reservation_check_out"}:
        action = {
            "reservation_cancel": "取消",
            "reservation_check_in": "签到",
            "reservation_check_out": "签退",
        }[name]
        rid = args.get("reservation_id")
        if rid is None:
            return f"请核对要办理的预约。\n\n确认{action}吗？"
        return f"请核对要办理的预约：\n- 预约 ID：{_short(rid)}\n\n确认{action}吗？"
    return ""


def clean_summary(text: str) -> str:
    """清洗摘要：去控制字符、打码凭证、压空白、封顶 800 字。"""
    cleaned = (text or "").strip()
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", cleaned)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    cleaned = _BEARER.sub("Bearer ***", cleaned)
    cleaned = _JWT.sub("***", cleaned)
    if len(cleaned) > _SUMMARY_MAX:
        cleaned = cleaned[:_SUMMARY_MAX] + "…"
    return cleaned


def _looks_like_summary(text: str) -> bool:
    """像不像一段「请核对」文案。太短、又没有换行或「确认」，就不当摘要用。"""
    stripped = (text or "").strip()
    if len(stripped) < 40:
        return False
    return "\n" in stripped or "确认" in stripped


def _message_text(message: Any) -> str:
    """兼容 LangChain 消息对象和 dict 两种形态。"""
    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(message, dict):
        raw = message.get("content") or ""
        return raw if isinstance(raw, str) else ""
    return ""


def _last_ai_text(messages: Any) -> str:
    """从后往前找最后一条模型正文。

    clerk 停住前通常已经写过核对摘要；优先用它。
    框架 payload 里的 description 是工具样板文案，这里不用。
    """
    if not messages:
        return ""
    for msg in reversed(list(messages)):
        kind = getattr(msg, "type", None) or (msg.get("type") if isinstance(msg, dict) else None)
        if kind in {"ai", "AIMessage", "AIMessageChunk"} or msg.__class__.__name__ in {
            "AIMessage",
            "AIMessageChunk",
        }:
            text = _message_text(msg).strip()
            if text:
                return text
    return ""


def _filter_allowed(review_configs: list, name: str) -> tuple[Decision, ...]:
    """从框架配置里只保留 approve/reject。

    写工具若配置空了，默认两者都有；非写工具默认只能拒。
    edit 即使出现在 review_configs 里也会被滤掉。
    """
    raw: list[str] = []
    for cfg in review_configs or []:
        if not isinstance(cfg, dict):
            continue
        if cfg.get("action_name") not in (None, name):
            continue
        for item in cfg.get("allowed_decisions") or []:
            if isinstance(item, str):
                raw.append(item)
    if not raw:
        return ("approve", "reject") if name in WRITE_TOOLS else ("reject",)
    out: list[Decision] = []
    for item in raw:
        if item in _SERVER_ALLOWED and item not in out:
            out.append(item)  # type: ignore[arg-type]
    return tuple(out) if out else ("reject",)


def _missing_fields(value: dict) -> tuple[str, ...]:
    """payload 自己带了 missing_fields 才透出；这里不主动推断缺哪项。"""
    raw = value.get("missing_fields") or []
    if not isinstance(raw, list):
        return ()
    fields = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            fields.append(item.strip()[:40])
        if len(fields) >= 20:
            break
    return tuple(fields)


def normalize_interrupts(
    items: list[Any],
    *,
    messages: Any = (),
    created_at: datetime | None = None,
) -> NormalizedInterrupt | None:
    """把框架 Interrupt 列表收成一份 NormalizedInterrupt。

    多 action → interrupt_type=multiple，只允许 reject。
    单个写工具 → interrupt_type=工具名，允许 approve/reject。
    认不出的 payload → unknown，只允许 reject（失败关闭）。
    """
    if not items:
        return None
    # 同一轮通常只处理第一份（流式侧已按 id 去重）。
    item = items[0]
    value = _as_value(item)
    if not isinstance(value, dict):
        value = {}
    interrupt_id = _as_id(item)

    # 分辨两种框架形状，决定恢复时怎么塞 Command。
    actions: list[dict] = []
    mode: Literal["batched", "per_call", "unknown"] = "unknown"
    if isinstance(value.get("action_requests"), list):
        mode = "batched"
        actions = [a for a in value["action_requests"] if isinstance(a, dict)]
    elif value.get("type") == "tool_approval":
        mode = "per_call"
        actions = [value]

    names = tuple(str(a.get("name") or "") for a in actions if a.get("name"))
    args = tuple(a.get("args") if isinstance(a.get("args"), dict) else {} for a in actions)

    # 允许的决定：多工具只能拒；单写工具可批可拒；其它失败关闭。
    if len(actions) > 1:
        interrupt_type = "multiple"
        allowed: tuple[Decision, ...] = ("reject",)
    elif len(actions) == 1 and names and names[0] in WRITE_TOOLS:
        interrupt_type = names[0]
        review = value.get("review_configs") if isinstance(value.get("review_configs"), list) else []
        allowed = _filter_allowed(review, names[0])
    elif len(actions) == 1 and names:
        interrupt_type = "unknown"
        allowed = ("reject",)
    else:
        interrupt_type = "unknown"
        allowed = ("reject",)

    # 摘要优先级：像核对文案的模型正文 → 按参数拼 → 通用一句。
    body = _last_ai_text(messages)
    synthesized = False
    if _looks_like_summary(body):
        summary = body
    elif actions:
        summary = synthesize_summary(names[0] if names else "", args[0] if args else {})
        synthesized = bool(summary)
    else:
        summary = ""
    if not summary:
        summary = "请确认是否继续办理。"
        synthesized = True
    return NormalizedInterrupt(
        interrupt_id=interrupt_id,
        mode=mode,
        interrupt_type=interrupt_type,
        action_names=names,
        # unknown 也至少按 1 个 action 计，方便 reject 时塞 decisions。
        action_count=max(len(actions), 1 if mode == "unknown" else len(actions)),
        allowed_decisions=allowed,
        summary=clean_summary(summary),
        summary_synthesized=synthesized,
        missing_fields=_missing_fields(value),
        created_at=created_at,
        args=args,
    )


def parse_checkpoint_ts(raw: Any) -> datetime | None:
    """解析存档时间戳。没有时区时按 UTC 看待。"""
    if isinstance(raw, datetime):
        dt = raw
    elif isinstance(raw, str) and raw.strip():
        text = raw.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def interrupt_expired(
    interrupt: NormalizedInterrupt,
    *,
    now: datetime,
    today: str,
    ttl_seconds: int,
) -> bool:
    """
    暂停是否失效。缺时间戳一律当过期（失败关闭）；跨天也过期。

    ttl_seconds <= 0 时只看是否还是「今天」；>0 再叠绝对超时。
   
    暂停发生时，图停在确认上，存档里留着那次中断。但这份确认不是永远有效。
    """
    created = interrupt.created_at
    if created is None:
        return True
    local = created.astimezone()
    if local.date().isoformat() != today:
        return True
    if ttl_seconds > 0 and now - created > timedelta(seconds=ttl_seconds):
        return True
    return False


def interrupt_expires_at(interrupt: NormalizedInterrupt, *, ttl_seconds: int) -> str | None:
    """给 /state 用的失效时刻：午夜与 TTL 里较早的那个。"""
    created = interrupt.created_at
    if created is None:
        return None
    local = created.astimezone()
    end_of_day = datetime.combine(
        local.date() + timedelta(days=1),
        time.min,
        tzinfo=local.tzinfo,
    )
    candidates = [end_of_day]
    if ttl_seconds > 0:
        candidates.append(local + timedelta(seconds=ttl_seconds))
    return min(candidates).isoformat(timespec="seconds")


def to_langgraph_resume(
    decision: ResumeDecision,
    *,
    mode: Literal["batched", "per_call", "unknown"],
    interrupt_id: str,
    action_count: int,
) -> dict:
    """把前端决定译成 Command(resume=...) 要的 dict。

    batched → {"decisions":[...]}；per_call → {interrupt_id: body}。
    多 action 只允许 reject，每个 action 各塞一份相同拒绝。
    """
    if decision.type == "approve":
        if action_count != 1:
            raise ValueError("只有单 action 才允许 approve")
        body: dict[str, Any] = {"type": "approve"}
    elif decision.type == "reject":
        message = (decision.message or "用户拒绝了本次操作").strip()[:200]
        body = {"type": "reject", "message": message}
    else:
        # edit 在 API 层就该被挡掉；这里再挡一次，防止误调用。
        raise ValueError("L2.5 不支持 edit")
    if mode == "per_call":
        if not interrupt_id:
            raise ValueError("per_call 缺少 interrupt_id")
        return {interrupt_id: body}
    if decision.type == "reject":
        return {"decisions": [dict(body) for _ in range(max(action_count, 1))]}
    return {"decisions": [body]}


async def load_pending_interrupt(key: str) -> NormalizedInterrupt | None:
    """按内部 checkpoint key 读还没决定的暂停。

    返回值就是 ai.py 里的 pending：
    - None：这条会话没有待确认
    - NormalizedInterrupt：还停着，可供预检、/state、恢复使用

    只看 saver.pending_writes 里 channel=__interrupt__ 的行。
    /state 和路由预检都走这里，不为查状态去造 Agent。
    """
    from harness_engineering.api_view.checkpointer import load_checkpoint_tuple

    tup = await load_checkpoint_tuple(key)
    if tup is None:
        return None
    # pending_writes 行大致是 (task_id, channel, value, ...)
    pending = getattr(tup, "pending_writes", None) or []
    items: list[Any] = []
    for row in pending:
        if not isinstance(row, (tuple, list)) or len(row) < 3:
            continue
        channel, value = row[1], row[2]
        if channel != "__interrupt__":
            continue
        items.extend(flatten_interrupt_value(value))
    if not items:
        return None
    checkpoint = getattr(tup, "checkpoint", None) or {}
    values = checkpoint.get("channel_values") or {}
    # ts 给 TTL；messages 给摘要优先取模型正文。
    created_at = parse_checkpoint_ts(checkpoint.get("ts"))
    return normalize_interrupts(
        items,
        messages=values.get("messages") or (),
        created_at=created_at,
    )


def write_fallback_text(events: list[dict]) -> str:
    """批准后写工具有结果、模型却没吐正文时，补一句不撒谎的说明。

    结果未知 → 让用户先去「我的预约」核对；
    业务失败 → 带上工具返回的 message；
    成功 → 短状态 + 预约 ID（有的话）。
    返回空串表示没有可说的，上层再走 EMPTY_ANSWER。
    """
    if any(item.get("error_code") == "WRITE_RESULT_UNKNOWN" for item in events):
        return "写请求结果未知，请先在「我的预约」核对，不要重复提交。"
    for item in reversed(events):
        if not item.get("ok"):
            src = item.get("src")
            message = ""
            if isinstance(src, dict):
                message = str(src.get("message") or "")
            elif isinstance(src, str):
                message = src
            if message:
                return f"操作未成功：{_short(message, 80)}。"
            continue
        src = item.get("src") if isinstance(item.get("src"), dict) else {}
        name = item.get("name")
        status_text = src.get("status_text") or "已提交"
        rid = src.get("id") or src.get("reservation_id")
        if name == "reservation_create" and rid is not None:
            return f"已提交预约（ID {rid}），当前状态：{status_text}。"
        if rid is not None:
            return f"操作已提交：{status_text}（预约 {rid}）。"
        return f"操作已提交：{status_text}。"
    return ""
