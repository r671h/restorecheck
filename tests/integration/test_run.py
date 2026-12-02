"""``restorecheck run`` end to end: local backup, docker engine, checks, report and exit code.

Tests that connect to the restored database run where restorecheck can reach it: on a Linux host
with Docker Engine, or inside a container with the Docker socket. Elsewhere (Docker Desktop on the
host) they are skipped; the outcome-only tests run everywhere.
"""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import docker
import pytest
from docker.errors import DockerException
from prometheus_client.parser import text_string_to_metric_families
from typer.testing import CliRunner

from restorecheck.cli import app
from restorecheck.errors import EngineError
from restorecheck.restore.access import detect_access

pytestmark = pytest.mark.integration

NO_NEGATIVE_TOTALS = "select count(*) = 0 from orders where total < 0"
GOOD_DUMP = """
CREATE TABLE orders (id int PRIMARY KEY, created_at timestamptz NOT NULL, total numeric NOT NULL);
INSERT INTO orders SELECT g, now(), g FROM generate_series(1, 1000) g;
CREATE TABLE customers (id int PRIMARY KEY);
INSERT INTO customers SELECT g FROM generate_series(1, 100) g;
"""


def _databases_reachable() -> bool:
    try:
        client = docker.from_env(timeout=30)
        try:
            detect_access(client)
        finally:
            client.close()
    except (EngineError, DockerException):
        return False
    return True


@pytest.fixture
def reachable_database() -> None:
    """Skip when restored databases cannot be reached from here; checked at run time, not
    while collecting, so that unit runs never touch Docker."""
    if not _databases_reachable():
        pytest.skip(
            "restored databases are not reachable from this host (run in a container or on Linux)"
        )


needs_reachable_database = pytest.mark.usefixtures("reachable_database")


def _config(tmp_path: Path, *, min_rows: int = 1000, extra: str = "") -> Path:
    backups = tmp_path / "backups"
    backups.mkdir(exist_ok=True)
    path = tmp_path / "restorecheck.yaml"
    path.write_text(
        f"""\
version: 1
targets:
  - name: shop
    source: {{type: local, path: "{backups.as_posix()}", pattern: "*.sql"}}
    restore: {{postgres_image: "postgres:17-alpine", timeout: 5m}}
    assertions:
      max_backup_age: 1h
      min_tables: 2
      tables:
        orders: {{min_rows: {min_rows}}}
      freshness:
        - {{table: orders, column: created_at, max_age: 1h}}
      sql:
        - name: no negative totals
          query: "{NO_NEGATIVE_TOTALS}"
state:
  path: "{(tmp_path / "state.json").as_posix()}"
{extra}""",
        encoding="utf-8",
    )
    return path


def _dump(tmp_path: Path, content: str) -> None:
    backups = tmp_path / "backups"
    backups.mkdir(exist_ok=True)
    (backups / "shop-2026-12-02.sql").write_text(content, encoding="utf-8")


def _run(config: Path, **env: str) -> tuple[int, dict[str, Any]]:
    result = CliRunner().invoke(app, ["run", "-c", str(config), "-o", "json"], env=env)
    return result.exit_code, json.loads(result.stdout)


@pytest.fixture(autouse=True)
def _no_leftovers() -> Iterator[None]:
    yield
    client = docker.from_env(timeout=30)
    try:
        managed: dict[str, str | list[str] | bool] = {"label": "restorecheck.target=shop"}
        assert client.containers.list(all=True, filters=managed) == []
    finally:
        client.close()


def _statuses(report: dict[str, Any]) -> dict[str, str]:
    [target] = report["targets"]
    return {check["name"]: check["status"] for check in target["assertions"]}


@needs_reachable_database
def test_good_backup_passes(tmp_path: Path) -> None:
    _dump(tmp_path, GOOD_DUMP)
    report_file = tmp_path / "out" / "last-report.json"
    textfile = tmp_path / "out" / "restorecheck.prom"
    outputs = (
        f'report: {{json_path: "{report_file.as_posix()}"}}\n'
        f'metrics: {{textfile: "{textfile.as_posix()}"}}\n'
    )
    code, report = _run(_config(tmp_path, extra=outputs))
    assert code == 0, report
    assert json.loads(report_file.read_text(encoding="utf-8")) == report
    families = {f.name for f in text_string_to_metric_families(textfile.read_text("utf-8"))}
    assert "restorecheck_last_run_success" in families
    assert report["status"] == "passed"
    assert _statuses(report) == {
        "backup_found": "passed",
        "max_backup_age": "passed",
        "restore_succeeded": "passed",
        "min_tables": "passed",
        "tables.orders.min_rows": "passed",
        "freshness.orders.created_at": "passed",
        "sql.no negative totals": "passed",
    }
    state = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert state["targets"]["shop"]["last_status"] == "passed"


@needs_reachable_database
def test_too_few_rows_fails(tmp_path: Path) -> None:
    _dump(tmp_path, GOOD_DUMP)
    code, report = _run(_config(tmp_path, min_rows=5000))
    assert code == 1
    [target] = report["targets"]
    rows = next(c for c in target["assertions"] if c["name"] == "tables.orders.min_rows")
    assert (rows["status"], rows["observed"], rows["expected"]) == ("failed", "1000", ">= 5000")


@needs_reachable_database
def test_backup_that_cannot_be_restored_fails(tmp_path: Path) -> None:
    _dump(tmp_path, "CREATE TABLE orders (id int);\nCREAT TABLE broken (id int);\n")
    code, report = _run(_config(tmp_path))
    assert code == 1
    statuses = _statuses(report)
    assert statuses["restore_succeeded"] == "failed"
    assert "min_tables" not in statuses


def test_missing_backup_fails(tmp_path: Path) -> None:
    code, report = _run(_config(tmp_path))
    assert code == 1
    assert _statuses(report) == {"backup_found": "failed"}


def test_unreachable_docker_cannot_verify(tmp_path: Path) -> None:
    _dump(tmp_path, GOOD_DUMP)
    code, report = _run(_config(tmp_path), DOCKER_HOST="tcp://127.0.0.1:1")
    assert code == 3
    [target] = report["targets"]
    assert target["status"] == "error"
    assert target["error"].startswith("Docker is not reachable")
