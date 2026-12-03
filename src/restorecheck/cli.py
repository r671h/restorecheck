"""Command-line interface (SPEC §3).

Options shared by several commands are defined once as ``Annotated`` types and accepted after the
command name, e.g. ``restorecheck run --config restorecheck.yaml``.
"""

import json
import os
from collections.abc import Sequence
from contextlib import closing
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from restorecheck import __version__
from restorecheck.clock import SystemClock
from restorecheck.config import (
    DockerRestore,
    LocalSource,
    RestorecheckConfig,
    Target,
    config_json_schema,
    load_config,
)
from restorecheck.config.units import parse_duration
from restorecheck.errors import ConfigError, EngineError, ExitCode, InfrastructureError
from restorecheck.logging import LogFormat, LogLevel, configure_logging
from restorecheck.outputs import publish
from restorecheck.report import render_table, to_json
from restorecheck.restore.cleanup import find_leftovers, remove_leftovers
from restorecheck.restore.docker_engine import connect
from restorecheck.runner import Runner
from restorecheck.scheduler import schedule_timezone
from restorecheck.serve.daemon import Daemon, SocketWakeup, signal_handlers
from restorecheck.state import StateStore

DOCKER_API_TIMEOUT = timedelta(seconds=60)

DEFAULT_CONFIG_PATH = Path("restorecheck.yaml")

app = typer.Typer(
    name="restorecheck",
    help="Prove that database backups can actually be restored.",
    no_args_is_help=True,
    add_completion=False,
    # Rich tracebacks print local variables by default, and locals can hold credentials.
    pretty_exceptions_show_locals=False,
)

ConfigOption = Annotated[
    Path,
    typer.Option(
        "--config",
        "-c",
        envvar="RESTORECHECK_CONFIG",
        dir_okay=False,
        help="Configuration file.",
    ),
]
LogLevelOption = Annotated[
    LogLevel,
    typer.Option(
        "--log-level",
        envvar="RESTORECHECK_LOG_LEVEL",
        case_sensitive=False,
        help="Minimum level of log events.",
    ),
]
LogFormatOption = Annotated[
    LogFormat,
    typer.Option(
        "--log-format",
        envvar="RESTORECHECK_LOG_FORMAT",
        case_sensitive=False,
        help="Log format; auto is JSON unless stderr is a terminal.",
    ),
]
TargetOption = Annotated[
    list[str] | None,
    typer.Option(
        "--target", "-t", metavar="NAME", help="Run only this target; repeat for several."
    ),
]


class OutputFormat(StrEnum):
    TABLE = "table"
    JSON = "json"


@app.command()
def run(
    config: ConfigOption = DEFAULT_CONFIG_PATH,
    target: TargetOption = None,
    output: Annotated[
        OutputFormat,
        typer.Option("--output", "-o", case_sensitive=False, help="Report format on stdout."),
    ] = OutputFormat.TABLE,
    fail_fast: Annotated[
        bool, typer.Option("--fail-fast", help="Stop after the first target that does not pass.")
    ] = False,
    log_level: LogLevelOption = LogLevel.INFO,
    log_format: LogFormatOption = LogFormat.AUTO,
) -> None:
    """Verify the latest backup of each target once and exit with the result.

    Exit codes: 0 all passed, 1 a backup is bad, 2 configuration error, 3 could not verify.
    """
    configure_logging(log_level, log_format)
    try:
        loaded = load_config(config, os.environ)
        targets = select_targets(loaded, target or [])
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=exc.exit_code) from None
    state = StateStore.load(Path(loaded.state.path)) if loaded.state else StateStore.disabled()
    result = Runner(clock=SystemClock(), state=state).run(targets, fail_fast=fail_fast)
    # Report file, notifications and metrics; their failures are logged, never the exit code.
    publish(loaded, result)
    if output is OutputFormat.JSON:
        typer.echo(json.dumps(to_json(result), indent=2))
    else:
        render_table(result, Console())
    raise typer.Exit(code=result.exit_code)


def select_targets(config: RestorecheckConfig, names: Sequence[str]) -> list[Target]:
    """The named targets in configuration order, or all of them when no name is given."""
    if not names:
        return list(config.targets)
    known = {target.name for target in config.targets}
    unknown = sorted(set(names) - known)
    if unknown:
        msg = f"unknown target: {', '.join(unknown)} (configured: {', '.join(sorted(known))})"
        raise ConfigError(msg)
    return [target for target in config.targets if target.name in names]


@app.command()
def serve(
    config: ConfigOption = DEFAULT_CONFIG_PATH,
    log_level: LogLevelOption = LogLevel.INFO,
    log_format: LogFormatOption = LogFormat.AUTO,
) -> None:
    """Run as a daemon: verify targets on their schedules and serve /metrics.

    Schedules are read in the time zone of TZ (default UTC). SIGHUP reloads the configuration;
    SIGTERM or Ctrl+C stops after running restores finish, within serve.shutdown_grace.
    """
    configure_logging(log_level, log_format)
    try:
        loaded = load_config(config, os.environ)
        tz = schedule_timezone(os.environ)
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=exc.exit_code) from None
    state = StateStore.load(Path(loaded.state.path)) if loaded.state else StateStore.disabled()
    with closing(SocketWakeup()) as wakeup:
        daemon = Daemon(
            config=loaded,
            config_path=config,
            environ=os.environ,
            tz=tz,
            clock=SystemClock(),
            state=state,
            wakeup=wakeup,
        )
        try:
            with signal_handlers(daemon):
                daemon.run()
        except InfrastructureError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=exc.exit_code) from None


@app.command()
def validate_config(
    config: ConfigOption = DEFAULT_CONFIG_PATH,
    log_level: LogLevelOption = LogLevel.INFO,
    log_format: LogFormatOption = LogFormat.AUTO,
) -> None:
    """Check the configuration file without running anything."""
    configure_logging(log_level, log_format)
    try:
        loaded = load_config(config, os.environ)
    except ConfigError as exc:
        # The message already lists every problem; a traceback would add nothing for the reader.
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=exc.exit_code) from None
    count = len(loaded.targets)
    typer.echo(f"{config}: valid, {count} target{'' if count == 1 else 's'}")
    for line in describe_targets(loaded):
        typer.echo(f"  {line}")


@app.command()
def schema() -> None:
    """Print the JSON Schema of the configuration file, for editor autocompletion."""
    typer.echo(json.dumps(config_json_schema(), indent=2))


def describe_targets(config: RestorecheckConfig) -> list[str]:
    """One aligned line per target: name, backup location, schedule, engine, assertion count.

    Secrets and endpoints are left out, so the output is safe to paste into a ticket or CI log.
    """
    rows = [_describe(target) for target in config.targets]
    widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]) - 1)]
    return [
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=False)) + row[-1]
        for row in rows
    ]


def _describe(target: Target) -> tuple[str, ...]:
    source = target.source
    if isinstance(source, LocalSource):
        location = f"{source.path.rstrip('/')}/{source.pattern}"
    else:
        location = f"s3://{source.bucket}/{source.prefix}{source.pattern}"
    schedule = f"schedule {target.schedule}" if target.schedule else "no schedule"
    restore = target.restore
    engine = (
        f"docker {restore.postgres_image}" if isinstance(restore, DockerRestore) else "external"
    )
    count = target.assertions.count()
    return (
        target.name,
        location,
        schedule,
        engine,
        f"  {count} assertion{'' if count == 1 else 's'}",
    )


@app.command()
def cleanup(
    older_than: Annotated[
        str | None,
        typer.Option(
            "--older-than",
            metavar="DURATION",
            help="Only remove what is older than this, e.g. 1h; keeps restores that are running.",
        ),
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="List what would be removed without removing it.")
    ] = False,
    log_level: LogLevelOption = LogLevel.INFO,
    log_format: LogFormatOption = LogFormat.AUTO,
) -> None:
    """Remove leftover containers, networks and volumes labelled restorecheck.managed=true."""
    configure_logging(log_level, log_format)
    try:
        age = parse_duration(older_than) if older_than is not None else None
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--older-than") from None
    try:
        client = connect(DOCKER_API_TIMEOUT)
        try:
            leftovers = find_leftovers(client, now=datetime.now(UTC), older_than=age)
            failures = [] if dry_run else remove_leftovers(client, leftovers)
        finally:
            client.close()
    except EngineError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=exc.exit_code) from None
    verb = "would remove" if dry_run else "removed"
    for item in leftovers:
        typer.echo(f"{verb} {item.kind} {item.name}")
    if not leftovers:
        typer.echo("nothing to clean up")
    for failure in failures:
        typer.echo(failure, err=True)
    if failures:
        raise typer.Exit(code=ExitCode.INFRASTRUCTURE_ERROR)


@app.command()
def version() -> None:
    """Print the restorecheck version."""
    typer.echo(f"restorecheck {__version__}")
