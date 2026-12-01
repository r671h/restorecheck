import json
import re
import runpy
import sys
from importlib.metadata import version

import pytest
from typer.testing import CliRunner

from restorecheck.cli import app

STUB_COMMANDS = ["run", "serve", "validate-config", "cleanup"]
_ANSI_STYLE = re.compile(r"\x1b\[[0-9;]*m")


def _plain(text: str) -> str:
    """Drop terminal styling.

    Typer renders help and usage errors through Rich, which emits ANSI styles even into a pipe when
    GITHUB_ACTIONS, FORCE_COLOR or PY_COLORS is set; "--log-format" then arrives split into styled
    pieces.
    """
    return _ANSI_STYLE.sub("", text)


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


def test_version_prints_the_package_version(runner: CliRunner) -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.stdout == f"restorecheck {version('restorecheck')}\n"


def test_help_lists_every_command(runner: CliRunner) -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in [*STUB_COMMANDS, "version"]:
        assert command in _plain(result.stdout)


def test_no_arguments_shows_help_as_a_usage_error(runner: CliRunner) -> None:
    result = runner.invoke(app, [])
    assert result.exit_code == 2
    assert "Usage" in _plain(result.output)


@pytest.mark.parametrize("command", STUB_COMMANDS)
def test_unimplemented_commands_exit_2(runner: CliRunner, command: str) -> None:
    result = runner.invoke(app, [command])
    assert result.exit_code == 2
    assert result.stderr == f"{command}: not implemented yet\n"
    assert result.stdout == ""


def test_shared_options_are_accepted_after_the_command(runner: CliRunner) -> None:
    result = runner.invoke(
        app,
        [
            "run",
            "--config",
            "custom.yaml",
            "--target",
            "shop-db",
            "--log-level",
            "debug",
            "--log-format",
            "json",
        ],
    )
    assert result.exit_code == 2
    log_line, message = result.stderr.splitlines()
    event = json.loads(log_line)
    assert (event["command"], event["config"], event["target"]) == ("run", "custom.yaml", "shop-db")
    assert message == "run: not implemented yet"


def test_options_fall_back_to_environment_variables(runner: CliRunner) -> None:
    env = {
        "RESTORECHECK_CONFIG": "from-env.yaml",
        "RESTORECHECK_LOG_LEVEL": "DEBUG",
        "RESTORECHECK_LOG_FORMAT": "json",
    }
    result = runner.invoke(app, ["validate-config"], env=env)
    event = json.loads(result.stderr.splitlines()[0])
    assert event["config"] == "from-env.yaml"


def test_config_defaults_to_restorecheck_yaml(runner: CliRunner) -> None:
    result = runner.invoke(app, ["serve", "--log-level", "debug", "--log-format", "json"])
    event = json.loads(result.stderr.splitlines()[0])
    assert event["config"] == "restorecheck.yaml"


def test_invalid_log_format_is_a_usage_error(runner: CliRunner) -> None:
    result = runner.invoke(app, ["run", "--log-format", "xml"])
    assert result.exit_code == 2
    assert "not implemented yet" not in result.stderr
    assert "--log-format" in _plain(result.stderr)


def test_python_dash_m_runs_the_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["restorecheck", "version"])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_module("restorecheck", run_name="__main__")
    assert exit_info.value.code == 0
    assert capsys.readouterr().out == f"restorecheck {version('restorecheck')}\n"
