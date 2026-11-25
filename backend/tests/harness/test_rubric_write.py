"""L3.6 写 rubric 加载与降级。"""

from __future__ import annotations

import logging

import pytest

from harness_engineering.agent import rubric


def _write_config(tmp_path, monkeypatch, text: str):
    path = tmp_path / "harness_config.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(rubric, "RUBRIC_PATH", path)
    monkeypatch.setattr(rubric, "RubricMiddleware", object)
    monkeypatch.setattr(rubric, "_middleware_warned", False)
    return path


_READ = (
    "version: 1\n"
    "rubric:\n"
    "  read_only:\n"
    "    enabled: true\n"
    "    max_iterations: 1\n"
    "    criteria: |\n"
    "      1. 只读准则底座\n"
)

_WRITE = (
    "  write:\n"
    "    enabled: true\n"
    "    max_iterations: 1\n"
    "    criteria: |\n"
    "      11. 写准则\n"
)


def test_load_rubric_merges_write(tmp_path, monkeypatch):
    _write_config(tmp_path, monkeypatch, _READ + _WRITE)
    text = rubric.load_rubric(write_enabled=True)
    assert text is not None
    assert "只读准则底座" in text
    assert "11." in text


def test_write_disabled_skips_write_section(tmp_path, monkeypatch):
    _write_config(tmp_path, monkeypatch, _READ + _WRITE)
    text = rubric.load_rubric(write_enabled=False)
    assert text is not None
    assert "只读准则底座" in text
    assert "11." not in text


def test_write_missing_falls_back_to_read(tmp_path, monkeypatch):
    _write_config(tmp_path, monkeypatch, _READ)
    text = rubric.load_rubric(write_enabled=True)
    assert text is not None
    assert "只读准则底座" in text
    assert "11." not in text


def test_write_enabled_false_falls_back(tmp_path, monkeypatch):
    body = _READ + (
        "  write:\n"
        "    enabled: false\n"
        "    max_iterations: 1\n"
        "    criteria: |\n"
        "      11. 写准则\n"
    )
    _write_config(tmp_path, monkeypatch, body)
    text = rubric.load_rubric(write_enabled=True)
    assert text is not None
    assert "11." not in text


def test_write_bad_max_iterations_ignored(tmp_path, monkeypatch, caplog):
    body = _READ + (
        "  write:\n"
        "    enabled: true\n"
        "    max_iterations: 2\n"
        "    criteria: |\n"
        "      11. 写准则\n"
    )
    _write_config(tmp_path, monkeypatch, body)
    with caplog.at_level(logging.WARNING, logger="lab_agent.agent.rubric"):
        text = rubric.load_rubric(write_enabled=True)
    assert text is not None
    assert "11." not in text
    assert any("write" in r.message and "max_iterations" in r.message for r in caplog.records)


def test_write_empty_criteria_ignored(tmp_path, monkeypatch, caplog):
    body = _READ + (
        "  write:\n"
        "    enabled: true\n"
        "    max_iterations: 1\n"
        "    criteria: ''\n"
    )
    _write_config(tmp_path, monkeypatch, body)
    with caplog.at_level(logging.WARNING, logger="lab_agent.agent.rubric"):
        text = rubric.load_rubric(write_enabled=True)
    assert text is not None
    assert "11." not in text
    assert any("criteria empty" in r.message for r in caplog.records)


def test_read_invalid_with_write_valid_returns_none(tmp_path, monkeypatch):
    body = (
        "version: 1\n"
        "rubric:\n"
        "  read_only:\n"
        "    enabled: false\n"
        "    max_iterations: 1\n"
        "    criteria: x\n"
        + _WRITE
    )
    _write_config(tmp_path, monkeypatch, body)
    assert rubric.load_rubric(write_enabled=True) is None


def test_version_invalid_returns_none(tmp_path, monkeypatch):
    body = "version: 2\nrubric:\n  read_only:\n    enabled: true\n    max_iterations: 1\n    criteria: x\n"
    _write_config(tmp_path, monkeypatch, body)
    assert rubric.load_rubric(write_enabled=True) is None


def test_middleware_unavailable_returns_none(tmp_path, monkeypatch, caplog):
    _write_config(tmp_path, monkeypatch, _READ + _WRITE)
    monkeypatch.setattr(rubric, "RubricMiddleware", None)
    monkeypatch.setattr(rubric, "_middleware_warned", False)
    with caplog.at_level(logging.WARNING, logger="lab_agent.agent.rubric"):
        assert rubric.load_rubric(write_enabled=True) is None
        assert rubric.load_rubric(write_enabled=True) is None
    assert sum(1 for r in caplog.records if "RubricMiddleware unavailable" in r.message) == 1


def test_write_off_does_not_warn_on_broken_write(tmp_path, monkeypatch, caplog):
    body = _READ + (
        "  write:\n"
        "    enabled: true\n"
        "    max_iterations: 2\n"
        "    criteria: |\n"
        "      11. 写准则正文不应出现在告警里\n"
    )
    _write_config(tmp_path, monkeypatch, body)
    with caplog.at_level(logging.WARNING, logger="lab_agent.agent.rubric"):
        text = rubric.load_rubric(write_enabled=False)
    assert text is not None
    assert not any("write" in r.message for r in caplog.records)
    assert not any("写准则正文" in r.message for r in caplog.records)


def test_repo_config_write_enabled():
    text = rubric.load_rubric(write_enabled=True)
    assert text is not None
    assert "11." in text
    assert "reservation_check_in" in text
    assert "reservation_check_out" in text


def test_repo_config_write_disabled():
    text = rubric.load_rubric(write_enabled=False)
    assert text is not None
    assert "11." not in text
    assert "search_lab_docs" in text


def test_load_readonly_wrapper_equals_write_off(tmp_path, monkeypatch):
    _write_config(tmp_path, monkeypatch, _READ + _WRITE)
    assert rubric.load_readonly_rubric() == rubric.load_rubric(write_enabled=False)


def test_warning_excludes_criteria_body(tmp_path, monkeypatch, caplog):
    secret = "SECRET_CRITERIA_BODY_SHOULD_NOT_LOG"
    body = _READ + (
        "  write:\n"
        "    enabled: true\n"
        "    max_iterations: 2\n"
        f"    criteria: |\n      {secret}\n"
    )
    _write_config(tmp_path, monkeypatch, body)
    with caplog.at_level(logging.WARNING, logger="lab_agent.agent.rubric"):
        rubric.load_rubric(write_enabled=True)
    assert not any(secret in r.message for r in caplog.records)
