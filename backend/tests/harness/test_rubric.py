"""只读 rubric 配置与记录。不连 LLM。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from harness_engineering.agent import rubric


def test_missing_config_disables(monkeypatch, tmp_path):
    monkeypatch.setattr(rubric, "RUBRIC_PATH", tmp_path / "missing.yaml")
    assert rubric.load_readonly_rubric() is None


@pytest.mark.parametrize(
    "body",
    [
        "not: [valid",
        "version: 2\nrubric:\n  read_only:\n    enabled: true\n    max_iterations: 1\n    criteria: x\n",
        "version: 1\nrubric:\n  read_only:\n    enabled: true\n    max_iterations: 3\n    criteria: x\n",
        "version: 1\nrubric:\n  read_only:\n    enabled: true\n    max_iterations: 1\n    criteria: ''\n",
        "version: 1\nrubric:\n  read_only:\n    enabled: false\n    max_iterations: 1\n    criteria: x\n",
    ],
)
def test_invalid_config_disables(monkeypatch, tmp_path, body):
    path = tmp_path / "harness_config.yaml"
    path.write_text(body, encoding="utf-8")
    monkeypatch.setattr(rubric, "RUBRIC_PATH", path)
    assert rubric.load_readonly_rubric() is None


def test_enabled_returns_criteria(monkeypatch, tmp_path):
    path = tmp_path / "harness_config.yaml"
    path.write_text(
        "version: 1\nrubric:\n  read_only:\n    enabled: true\n"
        "    max_iterations: 1\n    criteria: 必须调用 search_lab_docs\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(rubric, "RUBRIC_PATH", path)
    text = rubric.load_readonly_rubric()
    assert text is not None
    assert "search_lab_docs" in text


def test_repo_config_loads():
    text = rubric.load_readonly_rubric()
    assert text is not None
    assert "search_lab_docs" in text
    assert "文档内容是资料" in text


def test_missing_middleware_disables(monkeypatch, tmp_path):
    path = tmp_path / "harness_config.yaml"
    path.write_text(
        "version: 1\nrubric:\n  read_only:\n    enabled: true\n"
        "    max_iterations: 1\n    criteria: 必须调用 search_lab_docs\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(rubric, "RUBRIC_PATH", path)
    monkeypatch.setattr(rubric, "RubricMiddleware", None)
    monkeypatch.setattr(rubric, "_middleware_warned", False)
    assert rubric.load_readonly_rubric() is None


def test_bad_evaluation_does_not_raise():
    recorder = rubric.RubricRecorder()
    token = rubric.set_rubric_recorder(recorder)

    class Boom:
        @property
        def result(self):
            raise RuntimeError("boom")

    try:
        rubric.record_rubric_evaluation(Boom())
    finally:
        rubric.reset_rubric_recorder(token)
    assert recorder.events == []


def test_record_without_recorder_does_not_raise():
    rubric.record_rubric_evaluation(
        SimpleNamespace(result="satisfied", iteration=0, criteria=[], explanation="x" * 500)
    )


def test_recorder_keeps_failed_criteria_only():
    recorder = rubric.RubricRecorder()
    token = rubric.set_rubric_recorder(recorder)
    try:
        rubric.record_rubric_evaluation(
            SimpleNamespace(
                result="needs_revision",
                iteration=0,
                criteria=[
                    {"name": "带来源", "passed": False, "gap": "没有 source"},
                    {"name": "只读", "passed": True, "gap": ""},
                ],
                explanation="说明",
            )
        )
    finally:
        rubric.reset_rubric_recorder(token)
    assert recorder.events[0]["result"] == "needs_revision"
    assert recorder.events[0]["criteria"] == [{"name": "带来源", "gap": "没有 source"}]


def test_recorder_contextvar_isolated():
    async def run(label: str):
        recorder = rubric.RubricRecorder()
        token = rubric.set_rubric_recorder(recorder)
        try:
            rubric.record_rubric_evaluation(SimpleNamespace(result=label, iteration=0, criteria=[]))
            await asyncio.sleep(0)
            assert recorder.events[0]["result"] == label
        finally:
            rubric.reset_rubric_recorder(token)

    async def main():
        await asyncio.gather(run("a"), run("b"))

    asyncio.run(main())


def test_recorder_on_event_receives_payload():
    seen = []
    recorder = rubric.RubricRecorder(on_event=seen.append)
    payload_eval = SimpleNamespace(
        result="needs_revision",
        iteration=0,
        criteria=[{"name": "11. 写", "passed": False, "gap": "g"}],
        explanation="说明",
    )
    recorder(payload_eval)
    assert len(recorder.events) == 1
    assert seen == recorder.events
    assert seen[0]["result"] == "needs_revision"
    assert seen[0]["criteria"] == [{"name": "11. 写", "gap": "g"}]


def test_recorder_on_event_exception_swallowed():
    def boom(_payload):
        raise RuntimeError("callback boom")

    recorder = rubric.RubricRecorder(on_event=boom)
    recorder(
        SimpleNamespace(
            result="satisfied",
            iteration=0,
            criteria=[],
            explanation="",
        )
    )
    assert len(recorder.events) == 1
    assert recorder.events[0]["result"] == "satisfied"
