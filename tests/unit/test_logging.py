import io
import json
from typing import Any

import pytest
import structlog

from restorecheck.logging import (
    REDACTED,
    LogFormat,
    LogLevel,
    configure_logging,
    redact_text,
    resolve_format,
)


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def _closed_stream() -> io.StringIO:
    stream = io.StringIO()
    stream.close()
    return stream


def _json_lines(stream: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def _log_json(**event: object) -> dict[str, Any]:
    stream = io.StringIO()
    configure_logging(LogLevel.DEBUG, LogFormat.JSON, stream)
    structlog.get_logger().info("event", **event)
    [line] = _json_lines(stream)
    return line


@pytest.mark.parametrize(
    ("fmt", "stream", "expected"),
    [
        (LogFormat.AUTO, io.StringIO(), LogFormat.JSON),
        (LogFormat.AUTO, _Terminal(), LogFormat.CONSOLE),
        (LogFormat.AUTO, _closed_stream(), LogFormat.JSON),
        (LogFormat.JSON, _Terminal(), LogFormat.JSON),
        (LogFormat.CONSOLE, io.StringIO(), LogFormat.CONSOLE),
    ],
)
def test_resolve_format(fmt: LogFormat, stream: io.StringIO, expected: LogFormat) -> None:
    assert resolve_format(fmt, stream) is expected


def test_json_event_has_level_timestamp_and_fields() -> None:
    line = _log_json(target="shop-db")
    assert line["event"] == "event"
    assert line["level"] == "info"
    assert line["target"] == "shop-db"
    assert line["timestamp"].endswith("Z")


def test_events_below_the_level_are_dropped() -> None:
    stream = io.StringIO()
    configure_logging(LogLevel.WARNING, LogFormat.JSON, stream)
    log = structlog.get_logger()
    log.info("hidden")
    log.warning("shown")
    assert [line["event"] for line in _json_lines(stream)] == ["shown"]


def test_logs_go_to_stderr_by_default(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(LogLevel.INFO, LogFormat.JSON)
    structlog.get_logger().info("to-stderr")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["event"] == "to-stderr"


def test_console_format_has_no_colors_when_not_a_terminal() -> None:
    stream = io.StringIO()
    configure_logging(LogLevel.INFO, LogFormat.CONSOLE, stream)
    structlog.get_logger().info("restored", target="shop-db")
    output = stream.getvalue()
    assert "restored" in output
    assert "target=shop-db" in output
    assert "\x1b[" not in output


def test_values_of_secret_keys_are_masked() -> None:
    line = _log_json(
        password="hunter2",
        bot_token="123:abc",
        restore_dsn="host=db",
        aws_secret_access_key="xyz",
        slack_webhook_url="https://hooks.example/T0/B0/x",
        authorization="Bearer abc",
    )
    for key in (
        "password",
        "bot_token",
        "restore_dsn",
        "aws_secret_access_key",
        "slack_webhook_url",
        "authorization",
    ):
        assert line[key] == REDACTED


def test_keys_that_only_resemble_secrets_are_kept() -> None:
    line = _log_json(passed=True, tokens_seen=3, target="shop-db")
    assert line["passed"] is True
    assert line["tokens_seen"] == 3


def test_nested_secrets_are_masked() -> None:
    line = _log_json(source={"bucket": "backups", "credentials": {"key": "k"}, "token": "t"})
    assert line["source"] == {"bucket": "backups", "credentials": REDACTED, "token": REDACTED}


def test_url_passwords_are_removed_from_messages_and_values() -> None:
    line = _log_json(
        detail="connect to postgresql://app:s3cret@db:5432/shop failed",
        urls=["https://user:pw@example.com/x", "https://example.com/y"],
    )
    assert line["detail"] == f"connect to postgresql://app:{REDACTED}@db:5432/shop failed"
    assert line["urls"] == [f"https://user:{REDACTED}@example.com/x", "https://example.com/y"]


def _connect() -> None:
    raise RuntimeError("cannot reach postgresql://app:s3cret@db/shop")


@pytest.mark.parametrize("fmt", [LogFormat.JSON, LogFormat.CONSOLE])
def test_exception_messages_are_redacted(fmt: LogFormat) -> None:
    stream = io.StringIO()
    configure_logging(LogLevel.INFO, fmt, stream)
    try:
        _connect()
    except RuntimeError:
        structlog.get_logger().exception("restore failed")
    output = stream.getvalue()
    assert "s3cret" not in output
    assert f"postgresql://app:{REDACTED}@db/shop" in output
    assert "RuntimeError" in output


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("postgresql://app:s3cret@db/shop", f"postgresql://app:{REDACTED}@db/shop"),
        ("postgresql://app:p@ss@db/shop", f"postgresql://app:{REDACTED}@db/shop"),
        ("s3://:only-secret@minio:9000/b", f"s3://:{REDACTED}@minio:9000/b"),
        ("host=db password=s3cret user=app", f"host=db password={REDACTED} user=app"),
        ("host=db PASSWORD = s3cret", f"host=db PASSWORD = {REDACTED}"),
        ("postgresql://app@db/shop", "postgresql://app@db/shop"),
        ("https://example.com/path?a=b", "https://example.com/path?a=b"),
        ("user@example.com", "user@example.com"),
    ],
)
def test_redact_text(text: str, expected: str) -> None:
    assert redact_text(text) == expected
