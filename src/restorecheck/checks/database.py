"""Checks against the restored database (SPEC §7).

Every check runs in its own read-only transaction with a statement timeout, so a check can neither
change the database nor run forever, and one broken check does not affect the next. Identifiers
from the configuration are passed through ``psycopg.sql.Identifier``, never formatted into SQL.

Outcomes:

- ``failed``: the check ran and the backup does not meet it; a missing table or column counts, as
  the backup does not contain it;
- ``error``: the check could not be evaluated (timeout, lost connection, a broken SQL assertion).
"""

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Final

import psycopg
from psycopg import errors, sql
from psycopg.rows import TupleRow

from restorecheck import humanize
from restorecheck.checks.results import AssertionResult
from restorecheck.config import Assertions
from restorecheck.config.models import FreshnessAssertion, SqlAssertion, TableAssertion
from restorecheck.config.units import format_duration
from restorecheck.errors import EngineError
from restorecheck.logging import mask_values
from restorecheck.restore import RestoredDatabase

Connection = psycopg.Connection[TupleRow]
CONNECT_TIMEOUT: Final = 10

_USER_TABLES: Final = sql.SQL(
    "select count(*) from pg_catalog.pg_tables "
    "where schemaname not in ('pg_catalog', 'information_schema')"
)
_MISSING: Final = (errors.UndefinedTable, errors.UndefinedColumn, errors.InvalidSchemaName)


def connect(database: RestoredDatabase) -> AbstractContextManager[Connection]:
    """A connection to the restored database; transactions are opened per check."""
    try:
        return psycopg.connect(
            database.dsn.get_secret_value(),
            connect_timeout=CONNECT_TIMEOUT,
            autocommit=True,
            application_name="restorecheck",
        )
    except psycopg.Error as exc:
        # The message can name the host and user; the class is enough to act on.
        raise EngineError(
            f"cannot connect to the restored database ({type(exc).__name__})"
        ) from exc


def restore_succeeded(warnings: Sequence[str]) -> AssertionResult:
    observed = f"restored with {len(warnings)} warnings" if warnings else "restored"
    return AssertionResult("restore_succeeded", "passed", observed, "restored")


def restore_failed(message: str) -> AssertionResult:
    return AssertionResult("restore_succeeded", "failed", "failed", "restored", message)


def database_checks(
    connection: Connection, assertions: Assertions, *, now: datetime
) -> list[AssertionResult]:
    """Every configured check that needs the restored database, in configuration order."""
    timeout = assertions.statement_timeout
    checks: list[AssertionResult] = []
    if assertions.min_tables is not None:
        checks.append(_min_tables(connection, assertions.min_tables, timeout))
    for name, table in assertions.tables.items():
        checks.append(_min_rows(connection, name, table, timeout))
    for freshness in assertions.freshness:
        checks.append(_freshness(connection, freshness, timeout, now))
    for assertion in assertions.sql:
        checks.append(_sql(connection, assertion, timeout))
    return checks


def table_identifier(name: str) -> sql.Identifier:
    """``public.orders`` → ``"public"."orders"``; the configuration allows at most one dot."""
    return sql.Identifier(*name.split(".", 1))


def evaluate_sql_result(rows: Sequence[Sequence[Any]]) -> tuple[bool | None, str]:
    """``(passed, observed)`` for a SQL assertion; ``None`` when the result is unusable.

    Any: rows hold whatever types the user's query returns.
    """
    if len(rows) != 1 or len(rows[0]) != 1:
        return None, f"{len(rows)} rows of {len(rows[0]) if rows else 0} columns"
    value = rows[0][0]
    if value is None:
        return False, "NULL"
    if isinstance(value, bool):
        return value, str(value).lower()
    if isinstance(value, int | float | Decimal):
        return value > 0, str(value)
    return None, f"a value of type {type(value).__name__}"


def _query(
    connection: Connection,
    statement: sql.SQL | sql.Composed,
    timeout: timedelta,
    *,
    read_only: bool = True,
) -> list[TupleRow]:
    with connection.transaction():
        if read_only:
            connection.execute("SET TRANSACTION READ ONLY")
        milliseconds = int(timeout.total_seconds() * 1000)
        connection.execute(
            sql.SQL("SET LOCAL statement_timeout = {}").format(sql.Literal(milliseconds))
        )
        # No parameters are passed, so a '%' in a query is not taken as a placeholder.
        cursor = connection.execute(statement)
        # Statements such as ANALYZE return no result set at all.
        return cursor.fetchall() if cursor.description is not None else []


def _check(
    name: str,
    expected: str,
    timeout: timedelta,
    evaluate: Callable[[], tuple[bool | None, str]],
) -> AssertionResult:
    try:
        passed, observed = evaluate()
    except _MISSING as exc:
        return AssertionResult(name, "failed", "missing", expected, _describe(exc))
    except errors.QueryCanceled:
        return AssertionResult(
            name, "error", None, expected, f"did not finish within {format_duration(timeout)}"
        )
    except psycopg.Error as exc:
        return AssertionResult(name, "error", None, expected, _describe(exc))
    if passed is None:
        return AssertionResult(name, "error", observed, expected, "unexpected result")
    return AssertionResult(name, "passed" if passed else "failed", observed, expected)


def _describe(exc: psycopg.Error) -> str:
    return mask_values(exc.diag.message_primary or type(exc).__name__)


def _min_tables(connection: Connection, minimum: int, timeout: timedelta) -> AssertionResult:
    def evaluate() -> tuple[bool, str]:
        [(count,)] = _query(connection, _USER_TABLES, timeout)
        return count >= minimum, str(count)

    return _check("min_tables", f">= {minimum}", timeout, evaluate)


def _min_rows(
    connection: Connection, name: str, table: TableAssertion, timeout: timedelta
) -> AssertionResult:
    identifier = table_identifier(name)

    def evaluate() -> tuple[bool, str]:
        if table.estimate:
            # pg_restore leaves no statistics behind, so reltuples is -1 until the table is
            # analysed; ANALYZE samples the table instead of reading all of it.
            _query(connection, sql.SQL("ANALYZE {}").format(identifier), timeout, read_only=False)
            statement = sql.SQL(
                "select reltuples::bigint from pg_catalog.pg_class where oid = {}::regclass"
            ).format(sql.Literal(identifier.as_string(connection)))
        else:
            statement = sql.SQL("select count(*) from {}").format(identifier)
        [(count,)] = _query(connection, statement, timeout)
        observed = f"~{count}" if table.estimate else str(count)
        return count >= table.min_rows, observed

    return _check(f"tables.{name}.min_rows", f">= {table.min_rows}", timeout, evaluate)


def _freshness(
    connection: Connection, freshness: FreshnessAssertion, timeout: timedelta, now: datetime
) -> AssertionResult:
    statement = sql.SQL("select max({}) from {}").format(
        sql.Identifier(freshness.column), table_identifier(freshness.table)
    )

    def evaluate() -> tuple[bool | None, str]:
        [(newest,)] = _query(connection, statement, timeout)
        if newest is None:
            return False, "no rows"
        moment = _as_utc(newest)
        if moment is None:
            return None, f"a column of type {type(newest).__name__}"
        newest_age = now - moment
        # Only the age is reported, not the value itself, which comes from a restored row.
        return newest_age <= freshness.max_age, f"newest {humanize.age(newest_age)} old"

    name = f"freshness.{freshness.table}.{freshness.column}"
    return _check(name, f"<= {format_duration(freshness.max_age)} old", timeout, evaluate)


def _as_utc(value: object) -> datetime | None:
    if isinstance(value, datetime):
        # A timestamp without time zone is taken as UTC.
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime.combine(value, time(), tzinfo=UTC)
    return None


def _sql(connection: Connection, assertion: SqlAssertion, timeout: timedelta) -> AssertionResult:
    def evaluate() -> tuple[bool | None, str]:
        # The query comes from the configuration, which its operator controls like the backups.
        query = sql.SQL(assertion.query)
        return evaluate_sql_result(_query(connection, query, timeout))

    return _check(f"sql.{assertion.name}", "true or a number > 0", timeout, evaluate)
