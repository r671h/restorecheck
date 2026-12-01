from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from pydantic import SecretStr

from restorecheck import humanize
from restorecheck.checks import database
from restorecheck.checks.backup import backup_checks, backup_found, size_drop
from restorecheck.checks.database import (
    evaluate_sql_result,
    restore_failed,
    restore_succeeded,
    table_identifier,
)
from restorecheck.checks.results import AssertionResult, target_status
from restorecheck.config import Assertions
from restorecheck.errors import EngineError
from restorecheck.restore import RestoredDatabase
from restorecheck.sources import BackupRef, NoBackupFound

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
MIB = 1024**2


def _backup(age: timedelta = timedelta(hours=1), size: int = 20 * MIB) -> BackupRef:
    return BackupRef("shop.dump", size, NOW - age, "/backups/shop.dump")


def _checks(
    backup: BackupRef, previous: int | None = None, **settings: Any
) -> list[AssertionResult]:
    return backup_checks(
        backup,
        Assertions.model_validate(settings),
        now=NOW,
        previous_size=previous,
        state_enabled=True,
    )


def test_backup_found() -> None:
    assert backup_found(_backup()) == AssertionResult(
        "backup_found", "passed", "shop.dump", "a matching backup"
    )
    missing = backup_found(NoBackupFound("/backups matching *.dump"))
    assert (missing.status, missing.message) == (
        "failed",
        "no backup found in /backups matching *.dump",
    )


@pytest.mark.parametrize(
    ("age", "status", "observed"),
    [
        (timedelta(hours=25), "passed", "1d 1h"),
        (timedelta(hours=26), "passed", "1d 2h"),
        (timedelta(hours=26, seconds=1), "failed", "1d 2h"),
        (timedelta(seconds=-30), "passed", "0s"),
    ],
)
def test_max_backup_age(age: timedelta, status: str, observed: str) -> None:
    [result] = _checks(_backup(age=age), max_backup_age="26h")
    assert (result.name, result.status, result.observed, result.expected) == (
        "max_backup_age",
        status,
        observed,
        "<= 26h",
    )


@pytest.mark.parametrize(("size", "status"), [(10 * MIB, "passed"), (10 * MIB - 1, "failed")])
def test_min_backup_size(size: int, status: str) -> None:
    [result] = _checks(_backup(size=size), min_backup_size="10MB")
    assert (result.name, result.status, result.expected) == ("min_backup_size", status, ">= 10MB")


@pytest.mark.parametrize(
    ("previous", "status", "observed"),
    [
        (100, "passed", "50.0%"),
        (101, "failed", "50.5%"),
        (40, "passed", "no drop"),
    ],
)
def test_size_drop(previous: int, status: str, observed: str) -> None:
    result = size_drop(50, 50, previous_size=previous, state_enabled=True)
    assert (result.status, result.observed, result.expected) == (status, observed, "<= 50%")


def test_size_drop_without_state_or_history_passes_with_a_note() -> None:
    no_state = size_drop(1, 50, previous_size=100, state_enabled=False)
    assert (no_state.status, no_state.observed) == ("passed", None)
    assert "configure state.path" in no_state.message
    first_run = size_drop(1, 50, previous_size=None, state_enabled=True)
    assert "no earlier successful run" in first_run.message


def test_unconfigured_backup_checks_are_not_reported() -> None:
    assert _checks(_backup()) == []


def test_all_backup_checks_in_order() -> None:
    results = _checks(
        _backup(),
        previous=20 * MIB,
        max_backup_age="2h",
        min_backup_size="1MB",
        max_size_drop_percent=10,
    )
    assert [result.name for result in results] == [
        "max_backup_age",
        "min_backup_size",
        "max_size_drop_percent",
    ]
    assert all(result.passed for result in results)


# Database helpers --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([(True,)], (True, "true")),
        ([(False,)], (False, "false")),
        ([(3,)], (True, "3")),
        ([(0,)], (False, "0")),
        ([(-1.5,)], (False, "-1.5")),
        ([(Decimal("0.1"),)], (True, "0.1")),
        ([(None,)], (False, "NULL")),
        ([], (None, "0 rows of 0 columns")),
        ([(1,), (2,)], (None, "2 rows of 1 columns")),
        ([(1, 2)], (None, "1 rows of 2 columns")),
        ([("yes",)], (None, "a value of type str")),
        ([(date(2026, 1, 1),)], (None, "a value of type date")),
    ],
)
def test_evaluate_sql_result(
    rows: list[tuple[Any, ...]], expected: tuple[bool | None, str]
) -> None:
    assert evaluate_sql_result(rows) == expected


def test_table_identifier_quotes_each_part() -> None:
    assert table_identifier("orders").as_string(None) == '"orders"'
    assert table_identifier("public.Orders").as_string(None) == '"public"."Orders"'


def test_restore_results() -> None:
    assert restore_succeeded([]).observed == "restored"
    assert restore_succeeded(["a", "b"]).observed == "restored with 2 warnings"
    failed = restore_failed("the backup could not be restored: syntax error")
    assert (failed.name, failed.status, failed.message) == (
        "restore_succeeded",
        "failed",
        "the backup could not be restored: syntax error",
    )


def test_connection_failure_is_an_engine_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise psycopg.OperationalError('connection to "10.0.0.5" failed: password=secret')

    monkeypatch.setattr("restorecheck.checks.database.psycopg.connect", refuse)
    restored = RestoredDatabase(
        "10.0.0.5", 5432, "shop", "postgres", SecretStr("pw"), "17", "custom", timedelta(0)
    )
    with pytest.raises(
        EngineError, match=r"^cannot connect to the restored database \(OperationalError\)$"
    ):
        database.connect(restored)


@pytest.mark.parametrize(
    ("statuses", "error", "expected"),
    [
        ([], None, "passed"),
        (["passed", "passed"], None, "passed"),
        (["passed", "failed"], None, "failed"),
        (["error", "failed"], None, "failed"),
        (["passed", "error"], None, "error"),
        (["passed"], "Docker is not reachable", "error"),
        (["failed"], "timeout", "failed"),
    ],
)
def test_target_status(statuses: list[str], error: str | None, expected: str) -> None:
    assertions = tuple(AssertionResult("x", status, None, None) for status in statuses)  # type: ignore[arg-type]
    assert target_status(assertions, error) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [(0, "0B"), (1023, "1023B"), (1536, "1.5KB"), (10 * MIB, "10.0MB"), (3 * 1024**4, "3.0TB")],
)
def test_humanize_size(value: int, expected: str) -> None:
    assert humanize.size(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (timedelta(seconds=42), "42s"),
        (timedelta(minutes=3, seconds=5), "3m 5s"),
        (timedelta(hours=2, minutes=7), "2h 7m"),
        (timedelta(days=3, hours=4, minutes=5), "3d 4h"),
        (timedelta(seconds=-5), "0s"),
    ],
)
def test_humanize_age(value: timedelta, expected: str) -> None:
    assert humanize.age(value) == expected
