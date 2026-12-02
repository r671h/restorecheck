"""Run reports (SPEC §8): a JSON document and a short human-readable table.

Reports carry names, sizes, ages, durations and check results, never credentials or restored
data: check messages are already masked where they come from the database.
"""

import json
from datetime import timedelta
from pathlib import Path
from typing import Any, Final

from rich.console import Console
from rich.table import Table
from rich.text import Text

from restorecheck import __version__, humanize
from restorecheck.checks.results import RunResult, Status, TargetResult
from restorecheck.files import write_atomically
from restorecheck.logging import redact_text

REPORT_VERSION: Final = 1
_RUN_STATUS: Final[dict[int, Status]] = {0: "passed", 1: "failed", 3: "error"}
_STYLE: Final[dict[Status, str]] = {"passed": "green", "failed": "bold red", "error": "yellow"}


def to_json(run: RunResult) -> dict[str, Any]:
    """The report as a JSON-compatible dict; ``report_version`` changes with incompatible edits.

    Any: the values are JSON types of several kinds.
    """
    return {
        "report_version": REPORT_VERSION,
        "tool": "restorecheck",
        "version": __version__,
        "run_id": run.run_id,
        "started_at": run.started_at.isoformat(),
        "finished_at": run.finished_at.isoformat(),
        "status": _RUN_STATUS.get(int(run.exit_code), "error"),
        "exit_code": int(run.exit_code),
        "targets": [_target_json(target) for target in run.targets],
    }


def write_report(run: RunResult, path: Path) -> None:
    """Write the report atomically, so a reader never sees half a file. Raises `OSError`."""
    document = json.dumps(to_json(run), indent=2) + "\n"
    write_atomically(path, document.encode())


def _target_json(target: TargetResult) -> dict[str, Any]:
    backup = target.backup
    return {
        "name": target.target,
        "status": target.status,
        "started_at": target.started_at.isoformat(),
        "finished_at": target.finished_at.isoformat(),
        "duration_seconds": _seconds(target.finished_at - target.started_at),
        "backup": None
        if backup is None
        else {
            "name": backup.name,
            "location": backup.location,
            "size_bytes": backup.size,
            "modified_at": backup.modified_at.isoformat(),
            "age_seconds": _seconds(target.started_at - backup.modified_at),
        },
        "restore_duration_seconds": _seconds(target.restore_duration)
        if target.restore_duration is not None
        else None,
        "warnings": list(target.warnings),
        "assertions": [
            {
                "name": result.name,
                "status": result.status,
                "observed": result.observed,
                "expected": result.expected,
                "message": result.message or None,
            }
            for result in target.assertions
        ],
        "error": redact_text(target.error) if target.error else None,
        "previous_status": target.previous_status,
        "last_success_at": target.last_success_at.isoformat()
        if target.last_success_at is not None
        else None,
    }


def _seconds(value: timedelta) -> float:
    return round(value.total_seconds(), 3)


def render_table(run: RunResult, console: Console) -> None:
    """A compact block per target and a closing summary line."""
    for target in run.targets:
        console.print(_heading(target))
        if target.assertions:
            table = Table(show_edge=False, pad_edge=False, box=None, header_style="bold")
            for column in ("check", "result", "observed", "expected", "note"):
                table.add_column(column)
            for result in target.assertions:
                table.add_row(
                    result.name,
                    Text(result.status, style=_STYLE[result.status]),
                    result.observed or "",
                    result.expected or "",
                    result.message,
                )
            console.print(table)
        if target.error:
            console.print(Text(f"  error: {target.error}", style=_STYLE["error"]))
        for warning in target.warnings:
            console.print(Text(f"  warning: {warning}", style="dim"))
        console.print()
    console.print(_summary(run))


def _heading(target: TargetResult) -> Text:
    text = Text()
    text.append(target.target, style="bold")
    text.append("  ")
    text.append(target.status.upper(), style=_STYLE[target.status])
    if target.backup is not None:
        backup = target.backup
        backup_age = humanize.age(target.started_at - backup.modified_at)
        text.append(f"  {backup.name} ({humanize.size(backup.size)}, {backup_age} old)")
    if target.restore_duration is not None:
        text.append(f"  restore {target.restore_duration.total_seconds():.1f}s")
    total = (target.finished_at - target.started_at).total_seconds()
    text.append(f"  total {total:.1f}s")
    return text


def _summary(run: RunResult) -> Text:
    counts = dict.fromkeys(("passed", "failed", "error"), 0)
    for target in run.targets:
        counts[target.status] += 1
    parts = [f"{count} {status}" for status, count in counts.items() if count]
    summary = ", ".join(parts) if parts else "no targets"
    return Text(f"{summary} (exit {int(run.exit_code)})", style="bold")
