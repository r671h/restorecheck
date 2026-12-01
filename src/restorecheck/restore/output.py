"""Classifying what pg_restore and psql report while restoring (SPEC §6).

Restores run without stopping at the first error, as ``pg_restore`` does by default, so every
problem is seen. Problems that do not make the backup bad become warnings: a role or extension that
does not exist in the throwaway server, or settings only newer servers know. Everything else is an
error and fails the restore.

Summaries go into reports and notifications, so they never quote restored data: DETAIL, CONTEXT,
``Command was:`` and similar lines are dropped (they repeat SQL and row values), and quoted values
in error messages are masked.
"""

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from restorecheck.logging import redact_text

_SQL_ERROR: Final = re.compile(r"\b(?:ERROR|FATAL|PANIC):\s+(?P<message>.+)$")
# Failures of the tools themselves rather than of an SQL statement.
_TOOL_ERROR: Final = re.compile(
    r"^(?:pg_restore: error: |psql: error: |gzip: |gunzip: |bash: )(?P<message>.+)$"
)
_BENIGN: Final = tuple(
    re.compile(pattern)
    for pattern in (
        r'^role "[^"]+" does not exist',
        r'extension "[^"]+"',
        r"could not open extension control file",
        r"must be owner of extension",
        r'^schema "public" already exists',
        r"^must be owner of schema public",
        # SET lines written by a newer pg_dump, e.g. transaction_timeout (PostgreSQL 17).
        r"^unrecognized configuration parameter",
    )
)
_QUOTED: Final = re.compile(r"\"[^\"]*\"|'[^']*'")
MAX_MESSAGES: Final = 10
MAX_MESSAGE_LENGTH: Final = 300


@dataclass(frozen=True)
class Classification:
    errors: tuple[str, ...]
    warnings: tuple[str, ...]

    def summary(self) -> str:
        """The errors as one line for a report, e.g. ``syntax error at or near "…" (2 times)``."""
        return "; ".join(self.errors)


def classify(stderr: str, exit_code: int) -> Classification:
    """Sort the restore output into errors and warnings; both are de-duplicated and redacted."""
    errors: list[str] = []
    warnings: list[str] = []
    for line in stderr.splitlines():
        sql = _SQL_ERROR.search(line)
        if sql is not None:
            message = sql.group("message").strip()
            if any(pattern.search(message) for pattern in _BENIGN):
                warnings.append(_clean(message))
            else:
                errors.append(_mask(message))
            continue
        tool = _TOOL_ERROR.match(line.strip())
        if tool is not None:
            errors.append(_mask(tool.group("message").strip()))
    if exit_code != 0 and not errors and not warnings:
        # A failure without a recognisable message, e.g. a crashed tool: report the exit status.
        errors.append(f"the restore command exited with status {exit_code}")
    return Classification(_summarise(errors), _summarise(warnings))


def _mask(message: str) -> str:
    # Error messages can echo values from the dump ('invalid input syntax for type integer:
    # "abc"'), so every quoted fragment is replaced.
    return _clean(_QUOTED.sub(lambda match: f"{match.group(0)[0]}…{match.group(0)[0]}", message))


def _clean(message: str) -> str:
    text = redact_text(message)
    return text if len(text) <= MAX_MESSAGE_LENGTH else text[: MAX_MESSAGE_LENGTH - 1] + "…"


def _summarise(messages: Iterable[str]) -> tuple[str, ...]:
    counts = Counter(messages)
    unique = [f"{text} ({count} times)" if count > 1 else text for text, count in counts.items()]
    if len(unique) > MAX_MESSAGES:
        hidden = len(unique) - MAX_MESSAGES
        unique = [*unique[:MAX_MESSAGES], f"and {hidden} more"]
    return tuple(unique)


def summarise_log(lines: Iterable[str]) -> str:
    """Container log lines for an error message, without statements or quoted values."""
    kept = [
        _mask(line.strip())
        for line in lines
        if line.strip() and not re.search(r"\b(?:STATEMENT|DETAIL|CONTEXT|HINT):", line)
    ]
    return " | ".join(kept)
