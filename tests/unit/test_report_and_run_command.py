import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console
from typer.testing import CliRunner

from restorecheck import __version__
from restorecheck.checks.results import AssertionResult, RunResult, TargetResult
from restorecheck.cli import app
from restorecheck.report import render_table, to_json
from restorecheck.sources import BackupRef

T0 = datetime(2026, 12, 2, 4, 0, tzinfo=UTC)

PASSED = TargetResult(
    target="shop",
    status="passed",
    started_at=T0,
    finished_at=T0 + timedelta(seconds=55),
    backup=BackupRef(
        "shop.dump", 12 * 1024**2, T0 - timedelta(hours=3), "s3://backups/shop/shop.dump"
    ),
    restore_duration=timedelta(seconds=41.2),
    warnings=('role "shop_readonly" does not exist',),
    assertions=(
        AssertionResult("backup_found", "passed", "shop.dump", "a matching backup"),
        AssertionResult("tables.orders.min_rows", "passed", "1000", ">= 1000"),
    ),
)
FAILED = TargetResult(
    target="wiki",
    status="error",
    started_at=T0,
    finished_at=T0 + timedelta(seconds=2),
    error="Docker is not reachable (DockerException)",
)
RUN = RunResult("run-1", T0, T0 + timedelta(minutes=1), (PASSED, FAILED))


def test_json_report() -> None:
    report = to_json(RUN)
    assert report["report_version"] == 1
    assert report["version"] == __version__
    assert (report["run_id"], report["status"], report["exit_code"]) == ("run-1", "error", 3)
    shop, wiki = report["targets"]
    assert shop["backup"] == {
        "name": "shop.dump",
        "location": "s3://backups/shop/shop.dump",
        "size_bytes": 12 * 1024**2,
        "modified_at": "2026-12-02T01:00:00+00:00",
        "age_seconds": 10800.0,
    }
    assert shop["restore_duration_seconds"] == 41.2
    assert shop["assertions"][1] == {
        "name": "tables.orders.min_rows",
        "status": "passed",
        "observed": "1000",
        "expected": ">= 1000",
        "message": None,
    }
    assert wiki["backup"] is None
    assert wiki["error"] == "Docker is not reachable (DockerException)"
    json.dumps(report)  # serialisable as is


def test_table_output() -> None:
    stream = io.StringIO()
    render_table(RUN, Console(file=stream, width=120, color_system=None))
    text = stream.getvalue()
    assert "shop  PASSED  shop.dump (12.0MB, 3h 0m old)  restore 41.2s  total 55.0s" in text
    assert "tables.orders.min_rows" in text
    assert 'warning: role "shop_readonly" does not exist' in text
    assert "wiki  ERROR  total 2.0s" in text
    assert "error: Docker is not reachable (DockerException)" in text
    assert text.rstrip().endswith("1 passed, 1 error (exit 3)")


def test_empty_run_summary() -> None:
    stream = io.StringIO()
    render_table(RunResult("r", T0, T0), Console(file=stream, color_system=None))
    assert stream.getvalue().strip() == "no targets (exit 0)"


# The command -------------------------------------------------------------------------------------

CONFIG = """\
version: 1
targets:
  - name: shop
    source: {type: local, path: /backups/shop, pattern: "*.dump"}
  - name: wiki
    source: {type: local, path: /backups/wiki, pattern: "*.sql.gz"}
"""


@pytest.fixture
def config_file(tmp_path: Path) -> Path:
    path = tmp_path / "restorecheck.yaml"
    path.write_text(CONFIG, encoding="utf-8")
    return path


@pytest.fixture
def runs(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_run(self: object, targets: Any, *, fail_fast: bool = False) -> RunResult:
        calls.append({"targets": [t.name for t in targets], "fail_fast": fail_fast})
        return RUN

    monkeypatch.setattr("restorecheck.cli.Runner.run", fake_run)
    return calls


def test_run_prints_json_and_exits_with_the_result(
    config_file: Path, runs: list[dict[str, Any]]
) -> None:
    result = CliRunner().invoke(app, ["run", "-c", str(config_file), "--output", "json"])
    assert result.exit_code == 3
    assert json.loads(result.stdout)["run_id"] == "run-1"
    assert runs == [{"targets": ["shop", "wiki"], "fail_fast": False}]


def test_run_selects_targets_in_configuration_order(
    config_file: Path, runs: list[dict[str, Any]]
) -> None:
    result = CliRunner().invoke(
        app, ["run", "-c", str(config_file), "-t", "wiki", "-t", "shop", "--fail-fast"]
    )
    assert result.exit_code == 3
    assert runs == [{"targets": ["shop", "wiki"], "fail_fast": True}]
    assert "1 passed, 1 error (exit 3)" in result.stdout


def test_unknown_target_is_a_configuration_error(
    config_file: Path, runs: list[dict[str, Any]]
) -> None:
    result = CliRunner().invoke(app, ["run", "-c", str(config_file), "-t", "nope"])
    assert result.exit_code == 2
    assert result.stderr == "unknown target: nope (configured: shop, wiki)\n"
    assert runs == []


def test_invalid_configuration_exits_2(tmp_path: Path, runs: list[dict[str, Any]]) -> None:
    path = tmp_path / "restorecheck.yaml"
    path.write_text("version: 2\ntargets: []\n", encoding="utf-8")
    result = CliRunner().invoke(app, ["run", "-c", str(path)])
    assert result.exit_code == 2
    assert result.stderr.startswith("invalid configuration")
    assert runs == []


def test_state_file_is_used_when_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path = tmp_path / "state.json"
    path = tmp_path / "restorecheck.yaml"
    path.write_text(CONFIG + f"state:\n  path: {state_path.as_posix()}\n", encoding="utf-8")
    seen: list[bool] = []

    def fake_run(self: Any, targets: Any, *, fail_fast: bool = False) -> RunResult:
        seen.append(self.state.enabled)
        return RunResult("r", T0, T0)

    monkeypatch.setattr("restorecheck.cli.Runner.run", fake_run)
    result = CliRunner().invoke(app, ["run", "-c", str(path)])
    assert result.exit_code == 0
    assert seen == [True]
