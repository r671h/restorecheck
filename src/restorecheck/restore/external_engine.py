"""The ``external`` restore engine: restore into a PostgreSQL the user provides (SPEC §6).

Meant for a server that exists only for verification, such as a PostgreSQL sidecar in the same
Kubernetes pod. Safety rules this module keeps:

- a database that already holds objects is refused unless ``allow_non_empty`` is set, so a
  wrong DSN can never mix a backup into a live database;
- ``recreate_database`` drops and creates only the configured database (the configuration never
  accepts ``postgres``, ``template0`` or ``template1`` for it) and drops it again after the run,
  so no restored data stays behind;
- the password reaches ``pg_restore`` and ``psql`` through ``PGPASSWORD``, never the command line,
  where other users of the host could read it.

The client tools come from the tool image. A client older than the ``pg_dump`` that wrote the
backup, or a server older than the one it was taken from, is reported as a restore warning.
"""

import gzip
import os
import re
import shutil
import subprocess
import threading
import time
import zlib
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import IO, Final, Protocol

import psycopg
import structlog
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from pydantic import SecretStr

from restorecheck.config import ExternalRestore
from restorecheck.config.models import BackupFormat
from restorecheck.errors import EngineError, RestoreError, RunTimeoutError
from restorecheck.restore.base import ResolvedFormat, RestoredDatabase
from restorecheck.restore.formats import resolve_format
from restorecheck.restore.output import classify
from restorecheck.sources.base import CHUNK_SIZE

_log = structlog.get_logger(__name__)

CONNECT_TIMEOUT: Final = 10
# Where to connect while the configured database is dropped and created.
MAINTENANCE_DATABASES: Final = ("postgres", "template1")
# Output kept from a client tool: a broken dump can produce megabytes of errors.
MAX_OUTPUT: Final = 1024 * 1024
TOOL_VERSION_TIMEOUT: Final = 30.0
HEADER_SIZE: Final = 8192
# DROP DATABASE ... WITH (FORCE) ends other sessions; servers know it since PostgreSQL 13.
_FORCE_SINCE: Final = 130000
_CLIENT_VERSION: Final = re.compile(r"\(PostgreSQL\)\s+(\d+)")
_SERVER_VERSION: Final = re.compile(r"^(\d+)")
_DUMPED_BY: Final = re.compile(r"Dumped by pg_dump version:?\s+(\d+)")
_DUMPED_FROM: Final = re.compile(r"Dumped from database version:?\s+(\d+)")
# Anything outside the system schemas makes a database "not empty".
_OBJECT_COUNT: Final = sql.SQL(
    """
    SELECT
      (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND n.nspname !~ '^pg_(toast|temp)')
    + (SELECT count(*) FROM pg_namespace
        WHERE nspname NOT IN ('pg_catalog', 'information_schema', 'public')
          AND nspname !~ '^pg_')
    + (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname NOT IN ('pg_catalog', 'information_schema'))
    + (SELECT count(*) FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
        WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND n.nspname !~ '^pg_' AND t.typtype IN ('e', 'd', 'r', 'm'))
    + (SELECT count(*) FROM pg_extension WHERE extname <> 'plpgsql')
    """
)

PgConnection = psycopg.Connection[tuple[object, ...]]


@dataclass(frozen=True)
class ToolResult:
    exit_code: int
    output: str
    """stderr, or stderr and stdout together when stdout was asked for."""


class ToolRunner(Protocol):
    def __call__(
        self,
        command: Sequence[str],
        *,
        env: Mapping[str, str],
        deadline: float,
        stdin_gzip: Path | None = None,
        capture_stdout: bool = False,
    ) -> ToolResult:
        """Run a client tool until ``deadline`` (monotonic seconds); ``RunTimeoutError`` after it.

        With ``stdin_gzip`` the decompressed file is fed to the tool's standard input.
        """
        ...


@dataclass(frozen=True)
class Connection:
    """The DSN split into libpq keywords without the password, and the password."""

    params: Mapping[str, str]
    password: SecretStr | None

    @property
    def database(self) -> str:
        return self.params["dbname"]

    @property
    def host(self) -> str:
        return self.params.get("host") or "localhost"

    @property
    def port(self) -> int:
        return int(self.params.get("port") or 5432)

    @property
    def user(self) -> str:
        return self.params.get("user") or ""

    def conninfo(self, database: str | None = None) -> str:
        """A connection string without the password, safe for a command line."""
        params = dict(self.params)
        if database is not None:
            params["dbname"] = database
        return make_conninfo(**params)

    def with_password(self) -> SecretStr:
        params = dict(self.params)
        if self.password is not None:
            params["password"] = self.password.get_secret_value()
        return SecretStr(make_conninfo(**params))


def parse_dsn(dsn: SecretStr) -> Connection:
    """Split the DSN; the configuration already checked that it parses and names a database."""
    params = conninfo_to_dict(dsn.get_secret_value())
    password = params.pop("password", None)
    return Connection(
        params={key: str(value) for key, value in params.items()},
        password=SecretStr(str(password)) if password is not None else None,
    )


class Server(Protocol):
    """What the engine asks of the PostgreSQL server; raises `EngineError` on failure."""

    def object_count(self, connection: Connection) -> int: ...

    def recreate(self, connection: Connection) -> None: ...

    def drop(self, connection: Connection) -> None: ...

    def create_roles(self, connection: Connection, roles: Sequence[str]) -> None: ...

    def version(self, connection: Connection) -> str: ...


class PostgresServer:
    """`Server` over psycopg; every connection has a timeout."""

    def object_count(self, connection: Connection) -> int:
        with self._connect(connection) as conn:
            row = conn.execute(_OBJECT_COUNT).fetchone()
        return int(str(row[0])) if row else 0

    def recreate(self, connection: Connection) -> None:
        name = sql.Identifier(connection.database)
        with self._maintenance(connection) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} {}").format(name, _force(conn)))
            # template0, not template1: objects someone added to template1 must not appear.
            conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(name))

    def drop(self, connection: Connection) -> None:
        name = sql.Identifier(connection.database)
        with self._maintenance(connection) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} {}").format(name, _force(conn)))

    def create_roles(self, connection: Connection, roles: Sequence[str]) -> None:
        if not roles:
            return
        with self._connect(connection) as conn:
            for role in roles:
                # Roles belong to the whole server; one that exists is not an error.
                conn.execute(
                    sql.SQL(
                        "DO $$BEGIN CREATE ROLE {} NOLOGIN; "
                        "EXCEPTION WHEN duplicate_object THEN NULL; END$$"
                    ).format(sql.Identifier(role))
                )

    def version(self, connection: Connection) -> str:
        with self._connect(connection) as conn:
            row = conn.execute("SHOW server_version").fetchone()
        return str(row[0]) if row else ""

    @contextmanager
    def _connect(
        self, connection: Connection, database: str | None = None
    ) -> Iterator[PgConnection]:
        conn = _open(connection, database)
        with _session(conn):
            yield conn

    @contextmanager
    def _maintenance(self, connection: Connection) -> Iterator[PgConnection]:
        failure: EngineError | None = None
        for database in MAINTENANCE_DATABASES:
            try:
                conn = _open(connection, database)
            except EngineError as exc:
                failure = exc
                continue
            with _session(conn):
                yield conn
            return
        raise failure or EngineError("no maintenance database to connect to")


def _open(connection: Connection, database: str | None = None) -> PgConnection:
    name = database or connection.database
    try:
        return psycopg.connect(
            connection.conninfo(name),
            password=connection.password.get_secret_value() if connection.password else None,
            connect_timeout=CONNECT_TIMEOUT,
            autocommit=True,
            application_name="restorecheck",
        )
    except psycopg.Error as exc:
        # The message can repeat connection details; host, port and database are enough.
        raise EngineError(
            f"cannot connect to {connection.host}:{connection.port}/{name} ({type(exc).__name__})"
        ) from exc


@contextmanager
def _session(conn: PgConnection) -> Iterator[None]:
    try:
        with conn:
            yield
    except psycopg.Error as exc:
        # Messages about databases and roles name objects, never row values.
        first = str(exc).splitlines()[0] if str(exc) else ""
        raise EngineError(
            f"the restore server refused a statement ({type(exc).__name__}): {first}"
        ) from exc


def _force(conn: PgConnection) -> sql.Composable:
    return sql.SQL("WITH (FORCE)") if conn.info.server_version >= _FORCE_SINCE else sql.SQL("")


class ExternalEngine:
    """Restores into the database named by ``restore.dsn``."""

    def __init__(
        self,
        config: ExternalRestore,
        *,
        server: Server | None = None,
        run_tool: ToolRunner | None = None,
        clock: Callable[[], float] = time.monotonic,
        which: Callable[[str], str | None] = shutil.which,
    ) -> None:
        self._config = config
        self._server = server or PostgresServer()
        self._run_tool: ToolRunner = run_tool or run_tool_process
        self._clock = clock
        self._which = which

    @contextmanager
    def restore(
        self,
        backup: Path,
        *,
        backup_format: BackupFormat,
        target: str,
        run_id: str,
        timeout: timedelta | None = None,
    ) -> Iterator[RestoredDatabase]:
        config = self._config
        resolved = resolve_format(backup, backup_format)
        timeout = min(timeout, config.timeout) if timeout else config.timeout
        started = self._clock()
        deadline = started + timeout.total_seconds()
        connection = parse_dsn(config.dsn)
        log = _log.bind(target=target, run_id=run_id, database=connection.database)
        tool = self._tool("pg_restore" if resolved == "custom" else "psql")
        env = self._tool_env(connection)
        created = False
        try:
            if config.recreate_database:
                self._server.recreate(connection)
                created = True
            elif not config.allow_non_empty:
                self._require_empty(connection)
            self._server.create_roles(connection, config.roles)
            log.info("restore started", format=resolved, host=connection.host)
            result = self._run_tool(
                _restore_command(tool, resolved, backup, connection, no_owner=config.no_owner),
                env=env,
                deadline=deadline,
                stdin_gzip=backup if resolved == "plain-gzip" else None,
            )
            classified = classify(result.output, result.exit_code)
            if classified.errors:
                raise RestoreError(f"the backup could not be restored: {classified.summary()}")
            server_version = self._server.version(connection)
            warnings = (
                *classified.warnings,
                *version_warnings(
                    tool=Path(tool).stem,
                    client=self._client_major(tool, env, deadline),
                    header=self._dump_header(tool, backup, resolved, env, deadline),
                    server_version=server_version,
                ),
            )
            database = RestoredDatabase(
                host=connection.host,
                port=connection.port,
                database=connection.database,
                user=connection.user,
                password=connection.password or SecretStr(""),
                server_version=server_version,
                format=resolved,
                duration=timedelta(seconds=self._clock() - started),
                warnings=warnings,
                conninfo=connection.with_password(),
            )
            log.info(
                "restore finished",
                duration=round(database.duration.total_seconds(), 1),
                warnings=len(warnings),
            )
            yield database
            # The timeout covers the checks too, as with the docker engine.
            if self._clock() >= deadline:
                raise RunTimeoutError(f"the restore did not finish within {config.timeout}")
        finally:
            if created:
                self._drop(connection)

    def _require_empty(self, connection: Connection) -> None:
        count = self._server.object_count(connection)
        if count:
            raise EngineError(
                f"the database {connection.database} on {connection.host} is not empty "
                f"({count} objects): restoring into it would mix the backup with what is there. "
                "Point restore.dsn at an empty database, or set recreate_database: true "
                "(or allow_non_empty: true)"
            )

    def _drop(self, connection: Connection) -> None:
        try:
            self._server.drop(connection)
        except EngineError as exc:
            # Never raised: it would hide how the run ended. The next run drops it first.
            _log.error(
                "could not drop the restored database", database=connection.database, error=str(exc)
            )

    def _tool(self, name: str) -> str:
        path = self._which(name)
        if path is None:
            raise EngineError(
                f"{name} not found: the external engine needs the PostgreSQL client tools, "
                "which the restorecheck container image includes"
            )
        return path

    def _tool_env(self, connection: Connection) -> dict[str, str]:
        # Only these PG* settings reach the tools: others in the environment could add settings
        # (a service file, SSL options) the DSN does not mention.
        env = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
        env["PGCONNECT_TIMEOUT"] = str(CONNECT_TIMEOUT)
        env["PGAPPNAME"] = "restorecheck"
        if connection.password is not None:
            env["PGPASSWORD"] = connection.password.get_secret_value()
        return env

    def _dump_header(
        self,
        tool: str,
        backup: Path,
        backup_format: ResolvedFormat,
        env: Mapping[str, str],
        deadline: float,
    ) -> str:
        if backup_format == "custom":
            # The table of contents starts with the versions of pg_dump and of the server.
            listing = self._run_tool(
                [tool, "--list", str(backup)], env=env, deadline=deadline, capture_stdout=True
            )
            return listing.output[:HEADER_SIZE]
        try:
            if backup_format == "plain-gzip":
                with gzip.open(backup, "rb") as compressed:
                    head = compressed.read(HEADER_SIZE)
            else:
                with backup.open("rb") as plain:
                    head = plain.read(HEADER_SIZE)
        except (OSError, EOFError, zlib.error):
            # Without a readable header there is nothing to compare; the restore said the rest.
            return ""
        return head.decode("utf-8", "replace")

    def _client_major(self, tool: str, env: Mapping[str, str], deadline: float) -> int | None:
        result = self._run_tool(
            [tool, "--version"],
            env=env,
            deadline=min(deadline, self._clock() + TOOL_VERSION_TIMEOUT),
            capture_stdout=True,
        )
        return _number(_CLIENT_VERSION, result.output) if result.exit_code == 0 else None


def version_warnings(
    *, tool: str, client: int | None, header: str, server_version: str
) -> list[str]:
    """Warnings when the client or the server is older than what produced the backup."""
    warnings: list[str] = []
    dumped_by = _number(_DUMPED_BY, header)
    if dumped_by is not None and client is not None and client < dumped_by:
        warnings.append(
            f"{tool} {client} is older than the pg_dump {dumped_by} that wrote the backup; "
            "objects it does not know may be missing"
        )
    dumped_from = _number(_DUMPED_FROM, header)
    server = _number(_SERVER_VERSION, server_version)
    if dumped_from is not None and server is not None and server < dumped_from:
        warnings.append(
            f"the restore server runs PostgreSQL {server}, older than the {dumped_from} "
            "the backup was taken from"
        )
    return warnings


def _restore_command(
    tool: str,
    backup_format: ResolvedFormat,
    backup: Path,
    connection: Connection,
    *,
    no_owner: bool,
) -> list[str]:
    """Without the password; none of them stops at the first error (errors are classified)."""
    if backup_format == "custom":
        command = [tool, "--no-password", "--dbname", connection.conninfo()]
        if no_owner:
            command.append("--no-owner")
        return [*command, str(backup)]
    psql = [tool, "-X", "-q", "--no-password", "-o", os.devnull, "--dbname", connection.conninfo()]
    # plain-gzip arrives on standard input, decompressed by restorecheck: no shell is involved.
    return [*psql, "-f", str(backup)] if backup_format == "plain" else psql


def _number(pattern: re.Pattern[str], text: str) -> int | None:
    match = pattern.search(text)
    return int(match.group(1)) if match else None


def run_tool_process(
    command: Sequence[str],
    *,
    env: Mapping[str, str],
    deadline: float,
    stdin_gzip: Path | None = None,
    capture_stdout: bool = False,
) -> ToolResult:
    """Run ``command`` without a shell and return its exit code and output.

    The process is killed when ``deadline`` passes (`RunTimeoutError`). A broken gzip stream on
    standard input ends the tool too and is reported in its output, so the restore fails as it
    does with the docker engine.
    """
    name = Path(command[0]).name
    try:
        process = subprocess.Popen(  # noqa: S603 - a resolved tool path and fixed arguments
            list(command),
            stdin=subprocess.PIPE if stdin_gzip is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE if capture_stdout else subprocess.DEVNULL,
            stderr=subprocess.STDOUT if capture_stdout else subprocess.PIPE,
            env=dict(env),
        )
    except OSError as exc:
        raise EngineError(f"cannot start {name} ({exc.strerror})") from exc
    collected: list[bytes] = []
    reader = threading.Thread(
        target=_collect,
        args=(process.stdout if capture_stdout else process.stderr, collected),
        daemon=True,
    )
    reader.start()
    try:
        feed_error = ""
        if stdin_gzip is not None and process.stdin is not None:
            feed_error = _feed(stdin_gzip, process.stdin, deadline)
        exit_code = process.wait(timeout=max(deadline - time.monotonic(), 0.0))
    except subprocess.TimeoutExpired:
        raise RunTimeoutError(f"{name} did not finish within the restore timeout") from None
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        reader.join(timeout=5)
    output = b"".join(collected).decode("utf-8", "replace")
    if feed_error:
        return ToolResult(exit_code or 1, f"{output}\ngunzip: {feed_error}")
    return ToolResult(exit_code, output)


def _collect(stream: IO[bytes] | None, collected: list[bytes]) -> None:
    if stream is None:
        return
    size = 0
    with stream:
        while chunk := stream.read(65536):
            # Reading goes on after the limit, so a chatty tool never blocks on a full pipe.
            if size < MAX_OUTPUT:
                collected.append(chunk[: MAX_OUTPUT - size])
                size += len(chunk)


def _feed(path: Path, stdin: IO[bytes], deadline: float) -> str:
    """Decompress ``path`` into ``stdin``; returns why the gzip stream broke, or ``""``."""
    try:
        with gzip.open(path, "rb") as source:
            while chunk := source.read(CHUNK_SIZE):
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired("gunzip", 0)
                stdin.write(chunk)
    except (EOFError, zlib.error, gzip.BadGzipFile) as exc:
        return f"the backup is not a complete gzip stream ({type(exc).__name__})"
    except OSError:
        # The tool closed its input early (a broken pipe); its own output says why.
        return ""
    finally:
        _close_quietly(stdin)
    return ""


def _close_quietly(stream: IO[bytes]) -> None:
    try:
        stream.close()
    except OSError:
        # Closing a pipe whose reader is gone fails the same way the last write did.
        return
