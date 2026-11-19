"""只读 rubric：加载仓库配置，记录评分结果。失败时不阻塞问答。"""

from __future__ import annotations

import logging
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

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
    # 生产环境没有 recorder 时只记摘要，不记 transcript。
    try:
        logger.info(
            "rubric result=%s iteration=%s failed=%s",
            getattr(evaluation, "result", ""),
            getattr(evaluation, "iteration", ""),
            [item.get("name") for item in _failed_criteria(evaluation)],
        )
    except Exception:
        logger.warning("rubric evaluation log failed", exc_info=True)


def load_readonly_rubric() -> str | None:
    """读取只读 rubric。配置缺失、非法或没有 RubricMiddleware 时返回 None。"""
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
        logger.warning("rubric config unreadable; rubric disabled", exc_info=True)
        return None


    if not isinstance(raw, dict) or raw.get("version") != 1:
        logger.warning("rubric config version invalid; rubric disabled")
        return None
    section = (raw.get("rubric") or {}).get("read_only")
    if not isinstance(section, dict):
        return None
    if section.get("enabled") is not True:
        return None
    if section.get("max_iterations") != RUBRIC_MAX_ITERATIONS:
        logger.warning("rubric max_iterations must be 1; rubric disabled")
        return None
    criteria = section.get("criteria")
    if not isinstance(criteria, str) or not criteria.strip():
        logger.warning("rubric criteria empty; rubric disabled")
        return None
    return criteria.strip()
