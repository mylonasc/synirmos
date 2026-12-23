"""Tests for stage-contextualized core logging and secret redaction."""

from __future__ import annotations

import io
import logging

import pytest

from synirmos.core.logging import (
    DEFAULT_LOG_LEVEL,
    LOG_LEVEL_ENV,
    LOGGER_NAME,
    StageContextFilter,
    StageFormatter,
    configure_logging,
    current_log_context,
    current_stage,
    get_log_level,
    get_logger,
    log_stage,
    parse_log_level,
    redact_context,
    set_log_level,
)


def test_parse_log_level_accepts_names_and_ints_and_rejects_invalid():
    assert parse_log_level("debug") == logging.DEBUG
    assert parse_log_level("INFO") == logging.INFO
    assert parse_log_level("warn") == logging.WARNING
    assert parse_log_level("WARNING") == logging.WARNING
    assert parse_log_level(logging.ERROR) == logging.ERROR
    with pytest.raises(ValueError, match="Unsupported log level"):
        parse_log_level("VERBOSE")
    assert parse_log_level("   ") == logging.INFO
    assert parse_log_level(None) == logging.INFO
    with pytest.raises(ValueError, match="Unsupported log level"):
        parse_log_level(True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="non-negative"):
        parse_log_level(-1)


def test_redact_context_masks_sensitive_keys():
    cleaned = redact_context(
        {
            "provider": "openai",
            "api_key": "sk-secret-123",
            "auth_token": "tok-abc",
            "ClientSecret": "xyz",
            "authorization": "Bearer abc",
            "nested": {"password": "pw", "model": "gpt-4.1-mini"},
        }
    )
    assert cleaned["provider"] == "openai"
    assert cleaned["api_key"] == "***"
    assert cleaned["auth_token"] == "***"
    assert cleaned["ClientSecret"] == "***"
    assert cleaned["authorization"] == "***"
    assert cleaned["nested"] == {"password": "***", "model": "gpt-4.1-mini"}


def test_nested_log_stage_scopes_stage_and_context_and_restores_on_error():
    assert current_stage() == "general"
    assert current_log_context() == {}

    with log_stage("studio.propose", run_id="r1", api_key="sk-secret"):
        assert current_stage() == "studio.propose"
        assert current_log_context() == {"run_id": "r1", "api_key": "***"}
        with log_stage("extraction"):
            assert current_stage() == "studio.propose.extraction"
            with log_stage("extraction.jere", model="gpt-4.1-mini"):
                assert current_stage() == "studio.propose.extraction.jere"
                with log_stage("extraction.jere.tool", tool="search_subject_text"):
                    assert current_stage() == "studio.propose.extraction.jere.tool"
                    assert current_log_context() == {
                        "run_id": "r1",
                        "api_key": "***",
                        "model": "gpt-4.1-mini",
                        "tool": "search_subject_text",
                    }
        assert current_stage() == "studio.propose"
        assert current_log_context() == {"run_id": "r1", "api_key": "***"}

        with pytest.raises(RuntimeError):
            with log_stage("validation", step=2):
                assert current_stage() == "studio.propose.validation"
                raise RuntimeError("boom")
        assert current_stage() == "studio.propose"

    assert current_stage() == "general"
    assert current_log_context() == {}


def test_configure_logging_env_level_and_stage_formatting(monkeypatch):
    stream = io.StringIO()
    monkeypatch.setenv(LOG_LEVEL_ENV, "DEBUG")
    logger = configure_logging(stream=stream, force=True)
    try:
        assert logger.name == LOGGER_NAME
        assert get_log_level() == "DEBUG"

        child = get_logger("synirmos.test.logging_sample")
        with log_stage("indexing", mode="hybrid", api_key="sk-never-log"):
            child.debug("Indexed %d items", 4)

        output = stream.getvalue()
        assert "[indexing]" in output
        assert "Indexed 4 items" in output
        assert "mode=hybrid" in output
        assert "api_key=***" in output
        assert "sk-never-log" not in output

        set_log_level("WARNING")
        assert get_log_level() == "WARNING"
        before = len(stream.getvalue())
        child.info("suppressed info message")
        assert len(stream.getvalue()) == before
        child.warning("visible warning message")
        assert "visible warning message" in stream.getvalue()
    finally:
        configure_logging(level=DEFAULT_LOG_LEVEL, force=True)


def test_stage_context_filter_and_formatter_defaults():
    record = logging.LogRecord(
        name="synirmos.unit",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="hello %s",
        args=("world",),
        exc_info=None,
    )
    assert StageContextFilter().filter(record) is True
    assert record.stage == "general"
    assert record.stage_context == {}
    formatted = StageFormatter().format(record)
    assert "[general]" in formatted
    assert "hello world" in formatted
