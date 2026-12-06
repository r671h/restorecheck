import gzip
import os
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr, ValidationError
from structlog.testing import capture_logs

from restorecheck.config import ExternalRestore, load_config
from restorecheck.errors import ConfigError, EngineError, RestoreError, RunTimeoutError
from restorecheck.restore import ExternalEngine, RestoredDatabase, open_engine
from restorecheck.restore.external_engine import (
    Connection,
    ToolResult,
    parse_dsn,
    run_tool_process,
    version_warnings,
)

PASSWORD = "s3cret-pass"
DSN = f"postgresql://restore:{PASSWORD}@db.internal:5433/verify?sslmode=require"
CUSTOM_HEADER = b"PGDMP\x01\x10\x00"
LISTING = """;
; Archive created at 2026-12-01 04:00:00 UTC
;     dbname: shop
;     Dumped from database version: 17.2
;     Dumped by pg_dump version: 17.2
;
"""


def config(**settings: Any) -> ExternalRestore:
    return ExternalRestore.model_validate({"engine": "external", "dsn": DSN, **settings})


@dataclass
class FakeServer:
    objects: int = 0
    server_version: str = "17.2"
    drop_error: EngineError | None = None
    calls: list[str] = field(default_factory=list)
    roles: list[str] = field(default_factory=list)

    def object_count(self, connection: Connection) -> int:
        self.calls.append(f"count {connection.database}")
        return self.objects

    def recreate(self, connection: Connection) -> None:
        self.calls.append(f"recreate {connection.database}")

    def drop(self, connection: Connection) -> None:
        self.calls.append(f"drop {connection.database}")
        if self.drop_error is not None:
            raise self.drop_error

    def create_roles(self, connection: Connection, roles: Sequence[str]) -> None:
        self.roles += roles

    def version(self, connection: Connection) -> str:
        return self.server_version


@dataclass
class FakeTools:
    restore: ToolResult = field(default_factory=lambda: ToolResult(0, ""))
    client: str = "pg_restore (PostgreSQL) 19.0 (Debian 19.0-2.pgdg13+1)"
    listing: str = LISTING
    commands: list[list[str]] = field(default_factory=list)
    envs: list[Mapping[str, str]] = field(default_factory=list)
    stdin: list[Path | None] = field(default_factory=list)

    def __call__(
        self,
        command: Sequence[str],
        *,
        env: Mapping[str, str],
        deadline: float,
        stdin_gzip: Path | None = None,
        capture_stdout: bool = False,
    ) -> ToolResult:
        self.commands.append(list(command))
        self.envs.append(env)
        self.stdin.append(stdin_gzip)
        if "--version" in command:
            return ToolResult(0, self.client)
        if "--list" in command:
            return ToolResult(0, self.listing)
        return self.restore


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def engine(
    settings: dict[str, Any] | None = None,
    server: FakeServer | None = None,
    tools: FakeTools | None = None,
    clock: Clock | None = None,
) -> tuple[ExternalEngine, FakeServer, FakeTools]:
    server = server or FakeServer()
    tools = tools or FakeTools()
    built = ExternalEngine(
        config(**(settings or {})),
        server=server,
        run_tool=tools,
        clock=clock or Clock(),
        which=lambda name: f"/usr/bin/{name}",
    )
    return built, server, tools


def backup(tmp_path: Path, content: bytes = CUSTOM_HEADER + b"rest of the archive") -> Path:
    path = tmp_path / "backup"
    path.write_bytes(content)
    return path


def restore(built: ExternalEngine, path: Path, backup_format: str = "auto") -> Any:
    return built.restore(path, backup_format=backup_format, target="shop", run_id="run-1")  # type: ignore[arg-type]


# Configuration ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "dsn",
    [DSN, "host=db port=5432 dbname=verify user=restore password=x", "postgresql:///verify"],
)
def test_dsn_forms_are_accepted(dsn: str) -> None:
    assert ExternalRestore.model_validate({"engine": "external", "dsn": dsn}).dsn


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        ({"dsn": "postgresql://restore:pw@db/"}, "dsn must name the database"),
        ({"dsn": "postgresql://restore:pw@db/template1"}, "template databases are never"),
        ({"dsn": "dbname=template0"}, "template databases are never"),
        (
            {"dsn": "postgresql://restore:pw@db/postgres", "recreate_database": True},
            "never drops the postgres database",
        ),
        ({"dsn": "host=db 'unterminated"}, "not a valid PostgreSQL connection string"),
    ],
)
def test_unsafe_or_unusable_dsns_are_rejected(settings: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError) as error:
        ExternalRestore.model_validate({"engine": "external", **settings})
    [problem] = error.value.errors()
    assert message in problem["msg"]
    assert "pw" not in problem["msg"]


def test_an_unsafe_dsn_is_reported_without_its_password(tmp_path: Path) -> None:
    path = tmp_path / "restorecheck.yaml"
    path.write_text(
        "version: 1\n"
        "targets:\n"
        "  - name: shop\n"
        "    source: {type: local, path: /backups, pattern: '*.dump'}\n"
        "    restore: {engine: external, dsn: '${DSN}'}\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError) as error:
        load_config(path, {"DSN": "postgresql://restore:hunter2@db/template1"})
    assert "template databases are never restored into" in str(error.value)
    assert "hunter2" not in str(error.value)


def test_open_engine_builds_the_external_engine() -> None:
    assert isinstance(open_engine(config()), ExternalEngine)


def test_the_dsn_is_split_from_its_password() -> None:
    connection = parse_dsn(SecretStr(DSN))
    assert (connection.host, connection.port, connection.database, connection.user) == (
        "db.internal",
        5433,
        "verify",
        "restore",
    )
    assert PASSWORD not in connection.conninfo()
    assert "sslmode=require" in connection.conninfo()
    assert "dbname=postgres" in connection.conninfo("postgres")
    assert PASSWORD in connection.with_password().get_secret_value()


# Restoring ----------------------------------------------------------------------------------------


def test_an_empty_database_is_restored_into(tmp_path: Path) -> None:
    built, server, tools = engine({"roles": ["shop_app"]})
    with restore(built, backup(tmp_path)) as database:
        assert database.database == "verify"
        assert database.server_version == "17.2"
        assert database.format == "custom"
        # The checks connect with every DSN parameter, SSL included.
        dsn = database.dsn.get_secret_value()
        assert "sslmode=require" in dsn
        assert PASSWORD in dsn
    assert server.calls == ["count verify"]
    assert server.roles == ["shop_app"]
    command = tools.commands[0]
    assert command[0] == "/usr/bin/pg_restore"
    assert command[-1] == str(tmp_path / "backup")
    # The password travels in the environment only.
    assert all(PASSWORD not in argument for argument in command)
    assert tools.envs[0]["PGPASSWORD"] == PASSWORD


def test_a_database_with_objects_is_refused(tmp_path: Path) -> None:
    built, _, tools = engine(server=FakeServer(objects=3))
    with (
        pytest.raises(EngineError, match=r"verify on db\.internal is not empty \(3 objects\)"),
        restore(built, backup(tmp_path)),
    ):
        pass
    assert tools.commands == []


def test_allow_non_empty_skips_the_check(tmp_path: Path) -> None:
    built, server, tools = engine({"allow_non_empty": True}, server=FakeServer(objects=3))
    with restore(built, backup(tmp_path)):
        pass
    assert server.calls == []
    assert len(tools.commands) == 3  # restore, --version, --list


def test_recreate_database_drops_it_again_afterwards(tmp_path: Path) -> None:
    built, server, _ = engine({"recreate_database": True}, server=FakeServer(objects=3))
    with restore(built, backup(tmp_path)):
        assert server.calls == ["recreate verify"]
    assert server.calls == ["recreate verify", "drop verify"]


def test_the_recreated_database_is_dropped_after_a_failed_restore(tmp_path: Path) -> None:
    tools = FakeTools(restore=ToolResult(1, "pg_restore: error: could not read from input file"))
    built, server, _ = engine({"recreate_database": True}, tools=tools)
    with (
        pytest.raises(RestoreError, match="could not read from input file"),
        restore(built, backup(tmp_path)),
    ):
        pass
    assert server.calls == ["recreate verify", "drop verify"]


def test_a_failed_drop_is_logged_not_raised(tmp_path: Path) -> None:
    server = FakeServer(drop_error=EngineError("cannot connect to db.internal:5433/postgres"))
    built, _, _ = engine({"recreate_database": True}, server=server)
    with capture_logs() as logs, restore(built, backup(tmp_path)):
        pass
    assert any(log["event"] == "could not drop the restored database" for log in logs)


def test_restore_errors_fail_the_restore_and_warnings_do_not(tmp_path: Path) -> None:
    output = (
        'pg_restore: error: could not execute query: ERROR:  role "shop_app" does not exist\n'
        'pg_restore: error: could not execute query: ERROR:  relation "orders" already exists\n'
    )
    built, _, _ = engine(tools=FakeTools(restore=ToolResult(1, output)))
    with (
        pytest.raises(RestoreError, match=r"relation \"…\" already exists"),
        restore(built, backup(tmp_path)),
    ):
        pass
    built, _, _ = engine(tools=FakeTools(restore=ToolResult(1, output.splitlines()[0])))
    with restore(built, backup(tmp_path)) as database:
        assert database.warnings == ('role "shop_app" does not exist',)


@pytest.mark.parametrize(
    ("content", "backup_format", "tool", "feeds_stdin"),
    [
        (b"-- PostgreSQL database dump\n", "auto", "psql", False),
        (gzip.compress(b"-- PostgreSQL database dump\n"), "auto", "psql", True),
    ],
)
def test_plain_dumps_go_to_psql(
    tmp_path: Path, content: bytes, backup_format: str, tool: str, feeds_stdin: bool
) -> None:
    built, _, tools = engine({"no_owner": True})
    path = backup(tmp_path, content)
    with restore(built, path, backup_format):
        pass
    command = tools.commands[0]
    assert command[0] == f"/usr/bin/{tool}"
    assert ("-f" in command) is not feeds_stdin
    assert tools.stdin[0] == (path if feeds_stdin else None)


def test_no_owner_reaches_pg_restore(tmp_path: Path) -> None:
    built, _, tools = engine({"no_owner": True})
    with restore(built, backup(tmp_path)):
        pass
    assert "--no-owner" in tools.commands[0]


def test_missing_client_tools_are_an_engine_error(tmp_path: Path) -> None:
    built = ExternalEngine(
        config(), server=FakeServer(), run_tool=FakeTools(), which=lambda _: None
    )
    with pytest.raises(EngineError, match="pg_restore not found"), restore(built, backup(tmp_path)):
        pass


def test_pg_variables_of_the_environment_do_not_reach_the_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PGSERVICE", "production")
    built, _, tools = engine()
    with restore(built, backup(tmp_path)):
        pass
    assert "PGSERVICE" not in tools.envs[0]
    assert tools.envs[0]["PGCONNECT_TIMEOUT"] == "10"


def test_checks_that_end_after_the_timeout_time_out(tmp_path: Path) -> None:
    clock = Clock()
    built, _, _ = engine({"timeout": "1m"}, clock=clock)
    with (
        pytest.raises(RunTimeoutError, match="did not finish within 0:01:00"),
        restore(built, backup(tmp_path)),
    ):
        clock.now += 61


def test_an_older_client_is_a_warning(tmp_path: Path) -> None:
    tools = FakeTools(client="pg_restore (PostgreSQL) 16.4")
    built, _, _ = engine(tools=tools)
    with restore(built, backup(tmp_path)) as database:
        assert database.warnings == (
            "pg_restore 16 is older than the pg_dump 17 that wrote the backup; "
            "objects it does not know may be missing",
        )


@pytest.mark.parametrize(
    ("client", "header", "server", "expected"),
    [
        (19, ";     Dumped by pg_dump version: 17.2", "17.2", []),
        (
            16,
            "-- Dumped by pg_dump version 17.2",
            "17.2",
            ["psql 16 is older than the pg_dump 17"],
        ),
        (
            19,
            "-- Dumped from database version 17.2",
            "15.8 (Debian 15.8-1)",
            ["the restore server runs PostgreSQL 15, older than the 17"],
        ),
        (None, "", "", []),
    ],
)
def test_version_warnings(
    client: int | None, header: str, server: str, expected: list[str]
) -> None:
    warnings = version_warnings(tool="psql", client=client, header=header, server_version=server)
    assert len(warnings) == len(expected)
    for warning, start in zip(warnings, expected, strict=True):
        assert warning.startswith(start)


# Running the tools --------------------------------------------------------------------------------


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def run(command: list[str], **options: Any) -> ToolResult:
    deadline = options.pop("deadline", time.monotonic() + 60)
    return run_tool_process(command, env={"PATH": ""}, deadline=deadline, **options)


def test_the_output_of_a_tool_is_returned() -> None:
    code = "import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"
    result = run(python(code))
    assert (result.exit_code, result.output.split()) == (3, ["err"])
    merged = run(python(code), capture_stdout=True)
    assert (merged.exit_code, sorted(merged.output.split())) == (3, ["err", "out"])


def test_a_gzip_file_is_fed_decompressed(tmp_path: Path) -> None:
    path = tmp_path / "dump.sql.gz"
    path.write_bytes(gzip.compress(b"x" * 300_000))
    code = "import sys; print(len(sys.stdin.buffer.read()), file=sys.stderr)"
    result = run(python(code), stdin_gzip=path)
    assert (result.exit_code, result.output.split()) == (0, ["300000"])


def test_a_broken_gzip_stream_is_reported_as_an_error(tmp_path: Path) -> None:
    path = tmp_path / "dump.sql.gz"
    # Random bytes barely compress, so half of the file is a stream cut in the middle.
    compressed = gzip.compress(os.urandom(300_000))
    path.write_bytes(compressed[: len(compressed) // 2])
    result = run(python("import sys; sys.stdin.buffer.read()"), stdin_gzip=path)
    assert result.exit_code == 1
    assert "gunzip: the backup is not a complete gzip stream (EOFError)" in result.output


def test_a_tool_that_stops_reading_early_is_no_error(tmp_path: Path) -> None:
    path = tmp_path / "dump.sql.gz"
    path.write_bytes(gzip.compress(bytes(range(256)) * 40_000))
    assert run(python("import sys; sys.exit(2)"), stdin_gzip=path).exit_code == 2


def test_a_tool_is_killed_at_the_deadline() -> None:
    started = time.monotonic()
    with pytest.raises(RunTimeoutError, match="did not finish within the restore timeout"):
        run(python("import time; time.sleep(30)"), deadline=started + 0.5)
    assert time.monotonic() - started < 10


def test_output_beyond_the_limit_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("restorecheck.restore.external_engine.MAX_OUTPUT", 1000)
    result = run(python("import sys; sys.stderr.write('e' * 200000)"))
    assert len(result.output) == 1000


def test_a_tool_that_cannot_start_is_an_engine_error(tmp_path: Path) -> None:
    with pytest.raises(EngineError, match="cannot start missing-tool"):
        run([str(tmp_path / "missing-tool")])


def test_restored_database_without_conninfo_builds_a_uri() -> None:
    database = RestoredDatabase(
        host="127.0.0.1",
        port=5432,
        database="shop",
        user="postgres",
        password=SecretStr("p@ss"),
        server_version="17",
        format="custom",
        duration=timedelta(0),
    )
    assert database.dsn.get_secret_value() == "postgresql://postgres:p%40ss@127.0.0.1:5432/shop"
