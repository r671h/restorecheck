"""The external engine against a real PostgreSQL server, with the local client tools.

Skipped where pg_restore or psql is missing; the container image and CI have them. The server and
the dumps use the major version of the local client, so the client reads every dump. The server
publishes its port to the test host; that is test infrastructure, not a container of the tool.
"""

import gzip
import re
import secrets
import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import pytest
from docker.models.containers import Container
from testcontainers.core.container import DockerContainer

from restorecheck.clock import SystemClock
from restorecheck.config import ExternalRestore, RestorecheckConfig
from restorecheck.errors import EngineError, RestoreError, RunTimeoutError
from restorecheck.restore import ExternalEngine
from restorecheck.runner import Runner
from restorecheck.state import StateStore

TOOLS_MISSING = shutil.which("pg_restore") is None or shutil.which("psql") is None
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(TOOLS_MISSING, reason="needs the PostgreSQL client tools on PATH"),
]

FORMATS = ["custom", "plain", "plain-gzip"]
SEED = """
CREATE ROLE shop_app NOLOGIN;
CREATE TABLE orders (id int PRIMARY KEY, total numeric(10, 2) NOT NULL);
INSERT INTO orders SELECT g, g * 1.5 FROM generate_series(1, 1000) g;
ALTER TABLE orders OWNER TO shop_app;
"""


def _client_major() -> str:
    output = subprocess.run(
        [shutil.which("pg_restore") or "pg_restore", "--version"],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout
    match = re.search(r"\(PostgreSQL\)\s+(\d+)", output)
    assert match is not None, output
    return match.group(1)


def _exec(container: Container, command: list[str]) -> bytes:
    result = container.exec_run(command, user="postgres", demux=True)
    # With demux=True docker-py returns (stdout, stderr); the type stubs do not model that.
    output: object = result.output
    assert isinstance(output, tuple)
    stdout, stderr = output
    assert result.exit_code == 0, (stderr or b"").decode()
    return bytes(stdout or b"")


@dataclass
class Server:
    host: str
    port: int
    password: str
    custom: bytes
    plain: bytes

    def dsn(self, database: str) -> str:
        return f"postgresql://postgres:{self.password}@{self.host}:{self.port}/{database}"

    def execute(
        self, database: str, statement: str, params: tuple[Any, ...] = ()
    ) -> list[tuple[Any, ...]]:
        with psycopg.connect(self.dsn(database), autocommit=True, connect_timeout=10) as conn:
            cursor = conn.execute(statement, params)
            return cursor.fetchall() if cursor.description else []

    def new_database(self, *, create: bool = True) -> str:
        name = f"verify_{uuid.uuid4().hex[:12]}"
        if create:
            self.execute("postgres", f'CREATE DATABASE "{name}"')
        return name

    def exists(self, database: str) -> bool:
        rows = self.execute("postgres", "SELECT 1 FROM pg_database WHERE datname = %s", (database,))
        return bool(rows)

    def dump(self, backup_format: str) -> bytes:
        if backup_format == "custom":
            return self.custom
        return self.plain if backup_format == "plain" else gzip.compress(self.plain)


@pytest.fixture(scope="module")
def server() -> Iterator[Server]:
    password = secrets.token_urlsafe(16)
    container = (
        DockerContainer(f"postgres:{_client_major()}-alpine")
        .with_env("POSTGRES_PASSWORD", password)
        .with_exposed_ports(5432)
    )
    with container:
        wrapped = container.get_wrapped_container()
        deadline = time.monotonic() + 120
        while wrapped.exec_run(["pg_isready", "-q", "-h", "127.0.0.1"]).exit_code != 0:
            assert time.monotonic() < deadline, "PostgreSQL did not start"
            time.sleep(0.5)
        _exec(wrapped, ["psql", "-X", "-c", "CREATE DATABASE source"])
        _exec(wrapped, ["psql", "-X", "-v", "ON_ERROR_STOP=1", "-d", "source", "-c", SEED])
        yield Server(
            host=container.get_container_host_ip(),
            port=int(container.get_exposed_port(5432)),
            password=password,
            custom=_exec(wrapped, ["pg_dump", "-Fc", "source"]),
            plain=_exec(wrapped, ["pg_dump", "source"]),
        )


def _engine(server: Server, database: str, **settings: Any) -> ExternalEngine:
    config = ExternalRestore.model_validate(
        {"engine": "external", "dsn": server.dsn(database), "roles": ["shop_app"], **settings}
    )
    return ExternalEngine(config)


def _backup(tmp_path: Path, content: bytes) -> Path:
    path = tmp_path / "backup"
    path.write_bytes(content)
    return path


def _restore(engine: ExternalEngine, path: Path) -> Any:
    return engine.restore(path, backup_format="auto", target="shop", run_id="run-1")


@pytest.mark.parametrize("backup_format", FORMATS)
def test_a_backup_is_restored_into_an_empty_database(
    server: Server, tmp_path: Path, backup_format: str
) -> None:
    database = server.new_database()
    path = _backup(tmp_path, server.dump(backup_format))
    with _restore(_engine(server, database), path) as restored:
        with psycopg.connect(restored.dsn.get_secret_value(), connect_timeout=10) as conn:
            row = conn.execute("SELECT count(*) FROM orders").fetchone()
        assert row == (1000,)
        assert restored.format == backup_format
        assert restored.server_version.startswith(_client_major())


def test_a_database_with_objects_is_refused(server: Server, tmp_path: Path) -> None:
    database = server.new_database()
    server.execute(database, "CREATE TABLE customers (id int)")
    path = _backup(tmp_path, server.custom)
    with (
        pytest.raises(EngineError, match=r"is not empty \(1 objects\)"),
        _restore(_engine(server, database), path),
    ):
        pass
    # Nothing was restored next to the existing table.
    assert server.execute(
        database, "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"
    ) == [(1,)]


def test_allow_non_empty_restores_next_to_existing_objects(server: Server, tmp_path: Path) -> None:
    database = server.new_database()
    server.execute(database, "CREATE TABLE customers (id int)")
    with _restore(
        _engine(server, database, allow_non_empty=True), _backup(tmp_path, server.custom)
    ):
        pass
    assert server.execute(database, "SELECT count(*) FROM orders") == [(1000,)]


def test_recreate_database_starts_empty_and_drops_it_afterwards(
    server: Server, tmp_path: Path
) -> None:
    database = server.new_database()
    server.execute(database, "CREATE TABLE leftover (id int)")
    engine = _engine(server, database, recreate_database=True)
    with _restore(engine, _backup(tmp_path, server.custom)):
        tables = server.execute(
            database, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        )
        assert tables == [("orders",)]
    assert not server.exists(database)


def test_recreate_database_creates_a_missing_database(server: Server, tmp_path: Path) -> None:
    database = server.new_database(create=False)
    with _restore(
        _engine(server, database, recreate_database=True), _backup(tmp_path, server.plain)
    ):
        assert server.exists(database)
    assert not server.exists(database)


@pytest.mark.parametrize(
    "content",
    [b"PGDMP" + b"\x00" * 100, gzip.compress(b"x" * 10)[:-6]],
    ids=["corrupt custom archive", "truncated gzip"],
)
def test_a_broken_backup_fails_the_restore(server: Server, tmp_path: Path, content: bytes) -> None:
    database = server.new_database()
    with (
        pytest.raises(RestoreError, match="the backup could not be restored"),
        _restore(_engine(server, database), _backup(tmp_path, content)),
    ):
        pass


def test_a_restore_that_takes_too_long_times_out(server: Server, tmp_path: Path) -> None:
    database = server.new_database()
    path = _backup(tmp_path, b"SELECT pg_sleep(60);\n")
    started = time.monotonic()
    with (
        pytest.raises(RunTimeoutError, match="psql did not finish within the restore timeout"),
        _restore(_engine(server, database, timeout="3s"), path),
    ):
        pass
    assert time.monotonic() - started < 30


def test_an_unreachable_server_is_an_engine_error(tmp_path: Path) -> None:
    config = ExternalRestore.model_validate(
        {"engine": "external", "dsn": "postgresql://postgres:pw@127.0.0.1:1/verify"}
    )
    with (
        pytest.raises(EngineError, match=r"cannot connect to 127\.0\.0\.1:1/verify"),
        _restore(ExternalEngine(config), _backup(tmp_path, b"PGDMP")),
    ):
        pass


def test_a_run_verifies_a_backup_through_the_external_engine(
    server: Server, tmp_path: Path
) -> None:
    backups = tmp_path / "backups"
    backups.mkdir()
    (backups / "shop.dump").write_bytes(server.custom)
    config = RestorecheckConfig.model_validate(
        {
            "version": 1,
            "targets": [
                {
                    "name": "shop",
                    "source": {"type": "local", "path": str(backups), "pattern": "*.dump"},
                    "restore": {
                        "engine": "external",
                        "dsn": server.dsn(server.new_database(create=False)),
                        "recreate_database": True,
                        "roles": ["shop_app"],
                    },
                    "assertions": {"min_tables": 1, "tables": {"orders": {"min_rows": 1000}}},
                }
            ],
        }
    )
    result = Runner(clock=SystemClock(), state=StateStore.disabled()).run(config.targets)
    [target] = result.targets
    assert (target.status, target.error) == ("passed", None)
    assert [check.status for check in target.assertions] == ["passed"] * len(target.assertions)
