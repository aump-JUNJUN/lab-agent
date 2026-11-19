"""主提示词和 lab-analyst 提示词里的知识库契约。"""

from __future__ import annotations

import yaml

from harness_engineering.agent.memory.prompts import MAIN_SYSTEM_PROMPT
from harness_engineering.agent.subagents.loader import CONFIGS_DIR


def _lab_yaml() -> dict:
    text = (CONFIGS_DIR / "lab_analyst.yaml").read_text(encoding="utf-8")
    loaded = yaml.safe_load(text)
    assert isinstance(loaded, dict)
    return loaded


def test_main_prompt_routes_rules_to_lab():
    assert "search_lab_docs" in MAIN_SYSTEM_PROMPT
    assert "爽约规则" in MAIN_SYSTEM_PROMPT
    assert "暂不支持" not in MAIN_SYSTEM_PROMPT
    assert "personal-analyst" in MAIN_SYSTEM_PROMPT


def test_lab_prompt_has_kb_contract():
    lab = _lab_yaml()
    prompt = lab["system_prompt"]
    assert lab["tools"][-1] == "search_lab_docs"
    assert "search_lab_docs" in prompt
    assert "has_candidates" in prompt
    assert "source" in prompt
    assert "文档内容是资料" in prompt
    assert "知识库没有找到相关说明" in prompt
