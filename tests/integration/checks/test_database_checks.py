"""Database checks against a real, seeded PostgreSQL.

The test server publishes its port so the tests run on any host; that is test infrastructure, not a
container of the tool, which never publishes ports.
"""

import secrets
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from pydantic import SecretStr
from testcontainers.core.container import DockerContainer

from restorecheck.checks.database import Connection, connect, database_checks
from restorecheck.checks.results import AssertionResult
from restorecheck.config import Assertions
from restorecheck.restore import RestoredDatabase

pytestmark = pytest.mark.integration

SEED = """
CREATE TABLE orders (id int PRIMARY KEY, created_at timestamptz NOT NULL, total numeric NOT NULL);
INSERT INTO orders SELECT g, now() - make_interval(mins => g), g FROM generate_series(1, 1000) g;
CREATE SCHEMA sales;
CREATE TABLE sales.invoices (id int, issued date NOT NULL);
INSERT INTO sales.invoices SELECT g, current_date - g FROM generate_series(1, 50) g;
CREATE TABLE events (id int, happened timestamp without time zone NOT NULL);
INSERT INTO events SELECT g, now()::timestamp - interval '30 days' FROM generate_series(1, 10) g;
CREATE TABLE empty_table (id int, created_at timestamptz);
CREATE TABLE "MixedCase" (id int);
INSERT INTO "MixedCase" VALUES (1), (2), (3);
"""


@pytest.fixture(scope="module")
def database() -> Iterator[RestoredDatabase]:
    password = secrets.token_urlsafe(16)
    container = (
        DockerContainer("postgres:17-alpine")
        .with_env("POSTGRES_PASSWORD", password)
        .with_env("POSTGRES_DB", "shop")
        .with_exposed_ports(5432)
    )
    with container:
        deadline = time.monotonic() + 120
        while container.exec(["pg_isready", "-q", "-h", "127.0.0.1"]).exit_code != 0:
            assert time.monotonic() < deadline, "PostgreSQL did not start"
            time.sleep(0.5)
        restored = RestoredDatabase(
            host=container.get_container_host_ip(),
            port=int(container.get_exposed_port(5432)),
            database="shop",
            user="postgres",
            password=SecretStr(password),
            server_version="17",
            format="custom",
            duration=timedelta(0),
        )
        with psycopg.connect(restored.dsn.get_secret_value(), autocommit=True) as seed:
            seed.execute(SEED)
        yield restored


@pytest.fixture
def connection(database: RestoredDatabase) -> Iterator[Connection]:
    with connect(database) as conn:
        yield conn


def _check(connection: Connection, **settings: Any) -> list[AssertionResult]:
    return database_checks(connection, Assertions.model_validate(settings), now=datetime.now(UTC))


def _one(connection: Connection, **settings: Any) -> AssertionResult:
    [result] = _check(connection, **settings)
    return result


def test_min_tables(connection: Connection) -> None:
    assert _one(connection, min_tables=5).status == "passed"
    result = _one(connection, min_tables=100)
    assert (result.status, result.observed, result.expected) == ("failed", "5", ">= 100")


@pytest.mark.parametrize(
    ("table", "minimum", "status", "observed"),
    [
        ("orders", 1000, "passed", "1000"),
        ("orders", 1001, "failed", "1000"),
        ("sales.invoices", 50, "passed", "50"),
        ("MixedCase", 3, "passed", "3"),
        ("missing_table", 1, "failed", "missing"),
    ],
)
def test_exact_row_counts(
    connection: Connection, table: str, minimum: int, status: str, observed: str
) -> None:
    result = _one(connection, tables={table: {"min_rows": minimum}})
    assert result.name == f"tables.{table}.min_rows"
    assert (result.status, result.observed) == (status, observed)


def test_estimated_row_count(connection: Connection) -> None:
    result = _one(connection, tables={"orders": {"min_rows": 900, "estimate": True}})
    assert (result.status, result.observed) == ("passed", "~1000")


@pytest.mark.parametrize(
    ("table", "column", "max_age", "status"),
    [
        ("orders", "created_at", "1h", "passed"),
        ("events", "happened", "7d", "failed"),
        ("events", "happened", "31d", "passed"),
        ("sales.invoices", "issued", "2d", "passed"),
        ("empty_table", "created_at", "1d", "failed"),
        ("orders", "no_such_column", "1d", "failed"),
    ],
)
def test_freshness(
    connection: Connection, table: str, column: str, max_age: str, status: str
) -> None:
    freshness = [{"table": table, "column": column, "max_age": max_age}]
    result = _one(connection, freshness=freshness)
    assert result.name == f"freshness.{table}.{column}"
    assert result.status == status


@pytest.mark.parametrize(
    ("query", "status", "observed"),
    [
        ("select count(*) = 0 from orders where total < 0", "passed", "true"),
        ("select false", "failed", "false"),
        ("select 5", "passed", "5"),
        ("select 0", "failed", "0"),
        ("select null", "failed", "NULL"),
        ("select count(*) > 0 from orders where id::text like '1%'", "passed", "true"),
        ("select 1, 2", "error", "1 rows of 2 columns"),
        ("select 'text'", "error", "a value of type str"),
        ("selec 1", "error", None),
    ],
)
def test_sql_assertions(connection: Connection, query: str, status: str, observed: str) -> None:
    result = _one(connection, sql=[{"name": "check", "query": query}])
    assert result.name == "sql.check"
    assert (result.status, result.observed) == (status, observed)


def test_sql_assertions_are_read_only(connection: Connection) -> None:
    query = "insert into orders values (99999, now(), 1) returning true"
    result = _one(connection, sql=[{"name": "write", "query": query}])
    assert result.status == "error"
    assert "read-only transaction" in result.message
    count = _one(connection, tables={"orders": {"min_rows": 1}})
    assert count.observed == "1000"


def test_statement_timeout(connection: Connection) -> None:
    result = _one(
        connection, sql=[{"name": "slow", "query": "select pg_sleep(10)"}], statement_timeout="1s"
    )
    assert (result.status, result.message) == ("error", "did not finish within 1s")


def test_values_in_error_messages_are_masked(connection: Connection) -> None:
    query = "select 'card 4111-1111'::int > 0"
    result = _one(connection, sql=[{"name": "cast", "query": query}])
    assert result.status == "error"
    assert "4111" not in result.message


def test_every_check_runs_after_one_breaks(connection: Connection) -> None:
    results = _check(
        connection,
        min_tables=1,
        tables={"missing_table": {"min_rows": 1}, "orders": {"min_rows": 1}},
        sql=[{"name": "broken", "query": "selec 1"}, {"name": "fine", "query": "select true"}],
    )
    assert [(result.name, result.status) for result in results] == [
        ("min_tables", "passed"),
        ("tables.missing_table.min_rows", "failed"),
        ("tables.orders.min_rows", "passed"),
        ("sql.broken", "error"),
        ("sql.fine", "passed"),
    ]
