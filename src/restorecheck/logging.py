"""Structured logging setup.

Logs go to stderr so that stdout stays free for machine-readable output such as
``run --output json``. The ``auto`` format renders JSON when stderr is not a terminal (containers,
CI, cron, journald) and human-friendly console output when it is.

Every event passes through a redaction processor before it is rendered: values of keys that name a
secret are masked, and passwords embedded in URLs or keyword DSNs are removed from all string
values, including exception messages and tracebacks.
"""

import logging
import re
import sys
from collections.abc import Mapping
from enum import StrEnum
from typing import Final, TextIO

import structlog
from structlog.typing import EventDict, Processor, WrappedLogger

REDACTED: Final = "***"


class LogFormat(StrEnum):
    """Output format of log events."""

    AUTO = "auto"
    JSON = "json"
    CONSOLE = "console"


class LogLevel(StrEnum):
    """Minimum level of log events that are written."""

    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


_LEVEL_NUMBERS: Final[Mapping[LogLevel, int]] = {
    LogLevel.DEBUG: logging.DEBUG,
    LogLevel.INFO: logging.INFO,
    LogLevel.WARNING: logging.WARNING,
    LogLevel.ERROR: logging.ERROR,
}

# Whole words of a key, so that "bot_token" and "aws_secret_access_key" match but "passed" does not.
_SECRET_KEY: Final = re.compile(
    r"(?:^|_)(?:password|passwd|pass|pwd|secret|token|dsn|authorization|api_?key|credentials?"
    r"|webhook_url)(?:$|_)"
)
# scheme://user:password@host. The password part is greedy up to the last "@" before the path, so an
# unescaped "@" inside the password is removed as well.
_URL_PASSWORD: Final = re.compile(r"(?P<prefix>\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s/:@]*):[^\s/]*@")
# libpq keyword DSNs: "host=db password=secret".
_KEYWORD_PASSWORD: Final = re.compile(r"(?P<key>\b(?:password|passwd|pwd)\s*=\s*)[^\s'\"]+", re.I)
_QUOTED: Final = re.compile(r"\"[^\"]*\"|'[^']*'")


def redact_text(text: str) -> str:
    """Remove passwords from URLs and keyword DSNs in ``text``."""
    text = _URL_PASSWORD.sub(rf"\g<prefix>:{REDACTED}@", text)
    return _KEYWORD_PASSWORD.sub(rf"\g<key>{REDACTED}", text)


def mask_values(text: str) -> str:
    """Replace every quoted fragment, e.g. in a database error message, with ``"…"``.

    PostgreSQL errors echo values (``invalid input syntax for type integer: "4111"``); masking them
    keeps restored data out of reports and notifications.
    """
    return redact_text(_QUOTED.sub(lambda match: f"{match.group(0)[0]}…{match.group(0)[0]}", text))


def _is_secret_key(key: str) -> bool:
    return _SECRET_KEY.search(key.lower().replace("-", "_")) is not None


def _redact_value(value: object) -> object:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, Mapping):
        return {
            key: REDACTED if _is_secret_key(str(key)) else _redact_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [_redact_value(item) for item in value]
    return value


def redact_secrets(_logger: WrappedLogger, _method_name: str, event_dict: EventDict) -> EventDict:
    """Structlog processor that masks secrets in an event before it is rendered."""
    return {
        key: REDACTED if _is_secret_key(key) else _redact_value(value)
        for key, value in event_dict.items()
    }


def _is_tty(stream: TextIO) -> bool:
    try:
        return stream.isatty()
    except ValueError:  # a closed stream is not a terminal
        return False


def resolve_format(fmt: LogFormat, stream: TextIO) -> LogFormat:
    """Turn ``auto`` into ``console`` on a terminal and ``json`` everywhere else."""
    if fmt is not LogFormat.AUTO:
        return fmt
    return LogFormat.CONSOLE if _is_tty(stream) else LogFormat.JSON


def configure_logging(
    level: LogLevel = LogLevel.INFO,
    fmt: LogFormat = LogFormat.AUTO,
    stream: TextIO | None = None,
) -> None:
    """Configure structlog for this process.

    This is the only process-wide setting of the tool: it runs once per CLI invocation, and modules
    obtain loggers with ``structlog.get_logger()``. ``stream`` defaults to the current
    ``sys.stderr``.
    """
    out = sys.stderr if stream is None else stream
    resolved = resolve_format(fmt, out)

    renderer: Processor
    if resolved is LogFormat.JSON:
        # Tracebacks become plain data before redaction, so exception messages are redacted too.
        exception_processor: Processor = structlog.processors.dict_tracebacks
        renderer = structlog.processors.JSONRenderer()
    else:
        exception_processor = structlog.processors.format_exc_info
        renderer = structlog.dev.ConsoleRenderer(
            colors=_is_tty(out),
            exception_formatter=structlog.dev.plain_traceback,
        )

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            exception_processor,
            redact_secrets,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(_LEVEL_NUMBERS[level]),
        logger_factory=structlog.PrintLoggerFactory(file=out),
        cache_logger_on_first_use=False,
    )
