"""Command-line interface (SPEC §3).

``version`` works; the other commands are placeholders that exit with code 2 until they are
implemented. Options shared by several commands are defined once as ``Annotated`` types and accepted
after the command name, e.g. ``restorecheck run --config restorecheck.yaml``.
"""

from pathlib import Path
from typing import Annotated, NoReturn

import structlog
import typer

from restorecheck import __version__
from restorecheck.errors import ExitCode
from restorecheck.logging import LogFormat, LogLevel, configure_logging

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
    str | None,
    typer.Option("--target", "-t", metavar="NAME", help="Run only this target."),
]


def _not_implemented(
    command: str,
    log_level: LogLevel,
    log_format: LogFormat,
    **context: object,
) -> NoReturn:
    configure_logging(log_level, log_format)
    structlog.get_logger().debug("command invoked", command=command, **context)
    typer.echo(f"{command}: not implemented yet", err=True)
    # Nothing ran, which is what code 2 means for a configuration error (SPEC §3).
    raise typer.Exit(code=ExitCode.CONFIG_ERROR)


@app.command()
def run(
    config: ConfigOption = DEFAULT_CONFIG_PATH,
    target: TargetOption = None,
    log_level: LogLevelOption = LogLevel.INFO,
    log_format: LogFormatOption = LogFormat.AUTO,
) -> None:
    """Verify the latest backup of each target once and exit with the result."""
    _not_implemented("run", log_level, log_format, config=str(config), target=target)


@app.command()
def serve(
    config: ConfigOption = DEFAULT_CONFIG_PATH,
    log_level: LogLevelOption = LogLevel.INFO,
    log_format: LogFormatOption = LogFormat.AUTO,
) -> None:
    """Run as a daemon: verify targets on their schedules and serve /metrics."""
    _not_implemented("serve", log_level, log_format, config=str(config))


@app.command()
def validate_config(
    config: ConfigOption = DEFAULT_CONFIG_PATH,
    log_level: LogLevelOption = LogLevel.INFO,
    log_format: LogFormatOption = LogFormat.AUTO,
) -> None:
    """Check the configuration file without running anything."""
    _not_implemented("validate-config", log_level, log_format, config=str(config))


@app.command()
def cleanup(
    config: ConfigOption = DEFAULT_CONFIG_PATH,
    log_level: LogLevelOption = LogLevel.INFO,
    log_format: LogFormatOption = LogFormat.AUTO,
) -> None:
    """Remove leftover containers and volumes labelled restorecheck.managed=true."""
    _not_implemented("cleanup", log_level, log_format, config=str(config))


@app.command()
def version() -> None:
    """Print the restorecheck version."""
    typer.echo(f"restorecheck {__version__}")
