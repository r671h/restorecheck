"""Checks on the backup itself, evaluated before it is restored (SPEC §7)."""

from datetime import datetime

from restorecheck import humanize
from restorecheck.checks.results import AssertionResult
from restorecheck.config import Assertions
from restorecheck.config.units import format_byte_size, format_duration
from restorecheck.sources import BackupRef, NoBackupFound


def backup_found(result: BackupRef | NoBackupFound) -> AssertionResult:
    if isinstance(result, NoBackupFound):
        return AssertionResult(
            "backup_found", "failed", "no backup", "a matching backup", result.message
        )
    return AssertionResult("backup_found", "passed", result.name, "a matching backup")


def backup_checks(
    backup: BackupRef,
    assertions: Assertions,
    *,
    now: datetime,
    previous_size: int | None,
    state_enabled: bool,
) -> list[AssertionResult]:
    """The configured checks that need only the backup's metadata."""
    results: list[AssertionResult] = []
    if assertions.max_backup_age is not None:
        limit = assertions.max_backup_age
        backup_age = now - backup.modified_at
        results.append(
            AssertionResult(
                "max_backup_age",
                "passed" if backup_age <= limit else "failed",
                humanize.age(backup_age),
                f"<= {format_duration(limit)}",
            )
        )
    if assertions.min_backup_size is not None:
        minimum = assertions.min_backup_size
        results.append(
            AssertionResult(
                "min_backup_size",
                "passed" if backup.size >= minimum else "failed",
                humanize.size(backup.size),
                f">= {format_byte_size(minimum)}",
            )
        )
    if assertions.max_size_drop_percent is not None:
        results.append(
            size_drop(
                backup.size,
                assertions.max_size_drop_percent,
                previous_size=previous_size,
                state_enabled=state_enabled,
            )
        )
    return results


def size_drop(
    size: int, limit_percent: float, *, previous_size: int | None, state_enabled: bool
) -> AssertionResult:
    """Shrinkage against the backup of the last successful run."""
    expected = f"<= {limit_percent:g}%"
    if not state_enabled:
        return AssertionResult(
            "max_size_drop_percent",
            "passed",
            None,
            expected,
            "not evaluated: configure state.path to compare with earlier runs",
        )
    if not previous_size:
        return AssertionResult(
            "max_size_drop_percent",
            "passed",
            None,
            expected,
            "not evaluated: no earlier successful run to compare with",
        )
    drop = (previous_size - size) / previous_size * 100
    observed = f"{drop:.1f}%" if drop > 0 else "no drop"
    return AssertionResult(
        "max_size_drop_percent",
        "passed" if drop <= limit_percent else "failed",
        observed,
        expected,
        f"previous successful backup: {humanize.size(previous_size)}",
    )
