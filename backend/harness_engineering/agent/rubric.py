"""rubric：加载仓库配置，记录评分结果。失败时不阻塞问答。

只读准则始终加载；写开关打开时追加 write 段。评审结果只进 trace。
"""

from __future__ import annotations

import logging
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

logger = logging.getLogger("lab_agent.agent.rubric")

try:
    from deepagents import RubricMiddleware
except ImportError:  # pragma: no cover - 版本兜底
    RubricMiddleware = None  # type: ignore[misc, assignment]

RUBRIC_MAX_ITERATIONS = 1
RUBRIC_PATH = Path(__file__).with_name("harness_config.yaml")
_middleware_warned = False


def _failed_criteria(evaluation: Any) -> list[dict[str, str]]:
    items = getattr(evaluation, "criteria", None) or []
    failed: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict) or item.get("passed") is not False:
            continue
        failed.append(
            {
                "name": str(item.get("name") or "")[:120],
                "gap": str(item.get("gap") or "")[:200],
            }
        )
    return failed


@dataclass
class RubricRecorder:
    """只记录 rubric 结果，不参与控制流。"""

    events: list[dict[str, Any]] = field(default_factory=list)
    on_event: Callable[[dict[str, Any]], None] | None = None

    def __call__(self, evaluation: Any) -> None:
        try:
            payload = {
                "result": str(getattr(evaluation, "result", "") or ""),
                "iteration": int(getattr(evaluation, "iteration", 0) or 0),
                "criteria": _failed_criteria(evaluation),
                "explanation": str(getattr(evaluation, "explanation", "") or "")[:300],
            }
        except Exception:
            logger.warning("rubric evaluation shape unexpected", exc_info=True)
            return

        self.events.append(payload)

        if self.on_event is not None:
            try:
                self.on_event(payload)
            except Exception:
                # 回调只影响 trace 摘要，不能影响评分或问答。
                logger.warning("rubric recorder callback failed")


_current_recorder: ContextVar[RubricRecorder | None] = ContextVar(
    "lab_rubric_recorder", default=None
)


def set_rubric_recorder(recorder: RubricRecorder | None):
    return _current_recorder.set(recorder)


def reset_rubric_recorder(token) -> None:
    _current_recorder.reset(token)


def record_rubric_evaluation(evaluation: Any) -> None:
    """评分回调。异常留在这里，不抛回 middleware。"""
    recorder = _current_recorder.get()
    if recorder is not None:
        recorder(evaluation)
        return
    # 生产环境没有 recorder 时只记数量，不记准则名称。
    try:
        failed = _failed_criteria(evaluation)
        logger.info(
            "rubric result=%s iteration=%s failed_count=%s",
            getattr(evaluation, "result", ""),
            getattr(evaluation, "iteration", ""),
            len(failed),
        )
    except Exception:
        logger.warning("rubric evaluation log failed", exc_info=True)


def _read_section(raw: dict[str, Any], name: str) -> str | None:
    """读一个 rubric 段；只接受 enabled=true、max_iterations=1、非空 criteria。"""
    root = raw.get("rubric")
    if not isinstance(root, dict):
        return None

    section = root.get(name)
    if not isinstance(section, dict):
        return None
    if section.get("enabled") is not True:
        return None
    if section.get("max_iterations") != RUBRIC_MAX_ITERATIONS:
        logger.warning("%s rubric max_iterations must be 1; ignored", name)
        return None

    criteria = section.get("criteria")
    if not isinstance(criteria, str) or not criteria.strip():
        logger.warning("%s rubric criteria empty; ignored", name)
        return None
    return criteria.strip()


def load_rubric(*, write_enabled: bool = False) -> str | None:
    """只读准则始终加载；写开关打开时追加 write 段。

    read_only 是底座：缺失/非法时整体关闭，保持现有行为。
    write 段只做追加：缺失/关闭/非法时退回只读，不影响聊天。
    write_enabled=False 时完全不读 write 段。
    """
    global _middleware_warned

    if RubricMiddleware is None:
        if not _middleware_warned:
            logger.warning("RubricMiddleware unavailable; rubric disabled")
            _middleware_warned = True
        return None

    try:
        raw = yaml.safe_load(RUBRIC_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except Exception:
        # 不打印 traceback：YAML 解析异常可能带出配置片段。
        logger.warning("rubric config unreadable; rubric disabled")
        return None

    if not isinstance(raw, dict) or raw.get("version") != 1:
        logger.warning("rubric config version invalid; rubric disabled")
        return None

    read = _read_section(raw, "read_only")
    if read is None:
        return None

    parts = [read]
    if write_enabled:
        write = _read_section(raw, "write")
        if write:
            parts.append(write)
    return "\n".join(parts)


def load_readonly_rubric() -> str | None:
    """兼容包装：L3.6 之前只有只读 rubric。"""
    return load_rubric(write_enabled=False)
