import json
import re
import runpy
import sys
from importlib.metadata import version
from pathlib import Path

import pytest
from typer.testing import CliRunner

from restorecheck.cli import app

STUB_COMMANDS = ["run", "serve"]
VALID_CONFIG = """\
version: 1
targets:
  - name: shop-db
    schedule: "0 4 * * *"
    source: {type: s3, bucket: backups, prefix: shop/, pattern: "*.dump", endpoint_url: "${S3}"}
    restore: {postgres_image: "postgres:16-alpine"}
    assertions: {min_tables: 10, tables: {orders: {min_rows: 1}}}
  - name: wiki
    source: {type: local, path: /backups/wiki/, pattern: "*.sql.gz"}
    restore: {engine: external, dsn: "${DSN}"}
    assertions: {min_tables: 1}
"""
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
    for command in ["run", "serve", "validate-config", "schema", "cleanup", "version"]:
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
    result = runner.invoke(app, ["serve"], env=env)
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


def test_validate_config_prints_a_summary(runner: CliRunner, tmp_path: Path) -> None:
    path = tmp_path / "restorecheck.yaml"
    path.write_text(VALID_CONFIG, encoding="utf-8")
    secret = "postgresql://app:hunter2@db/wiki"
    env = {"S3": "https://minio.internal:9000", "DSN": secret}
    result = runner.invoke(app, ["validate-config", "--config", str(path)], env=env)
    assert result.exit_code == 0, result.stderr
    # Columns are padded to the widest cell: 7, 24, 18 and 25 characters, two spaces apart.
    assert result.stdout.splitlines() == [
        f"{path}: valid, 2 targets",
        "  shop-db  s3://backups/shop/*.dump  schedule 0 4 * * *  docker postgres:16-alpine"
        "  2 assertions",
        "  wiki"
        + " " * 5
        + "/backups/wiki/*.sql.gz"
        + " " * 4
        + "no schedule"
        + " " * 9
        + "external"
        + " " * 19
        + "1 assertion",
    ]
    # Neither secrets nor endpoints appear in the summary.
    assert "hunter2" not in result.output
    assert "minio.internal" not in result.output


def test_validate_config_reports_problems_with_exit_2(runner: CliRunner, tmp_path: Path) -> None:
    path = tmp_path / "restorecheck.yaml"
    path.write_text(VALID_CONFIG.replace("min_tables: 10", "min_tables: -1"), encoding="utf-8")
    result = runner.invoke(app, ["validate-config", "-c", str(path)], env={"S3": "", "DSN": "x"})
    assert result.exit_code == 2
    assert result.stdout == ""
    assert result.stderr.splitlines() == [
        f"invalid configuration {path}:",
        "  targets[0].assertions.min_tables: must be >= 0",
    ]


def test_validate_config_reports_a_missing_file(runner: CliRunner, tmp_path: Path) -> None:
    path = tmp_path / "absent.yaml"
    result = runner.invoke(app, ["validate-config", "-c", str(path)])
    assert result.exit_code == 2
    assert result.stderr == f"configuration file not found: {path}\n"


def test_schema_prints_the_json_schema(runner: CliRunner) -> None:
    result = runner.invoke(app, ["schema"])
    assert result.exit_code == 0
    schema = json.loads(result.stdout)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["title"] == "restorecheck configuration"
    assert schema["required"] == ["version", "targets"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["targets"]["minItems"] == 1
    docker = schema["$defs"]["DockerRestore"]["properties"]
    assert docker["timeout"]["default"] == "30m"


def test_python_dash_m_runs_the_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["restorecheck", "version"])
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_module("restorecheck", run_name="__main__")
    assert exit_info.value.code == 0
    assert capsys.readouterr().out == f"restorecheck {version('restorecheck')}\n"
