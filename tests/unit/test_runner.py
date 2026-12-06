from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from restorecheck.checks.results import AssertionResult
from restorecheck.config import Target
from restorecheck.errors import EngineError, ExitCode, RestoreError, RunTimeoutError, SourceError
from restorecheck.restore import RestoredDatabase
from restorecheck.runner import Runner
from restorecheck.sources import BackupRef, NoBackupFound
from restorecheck.state import StateStore

NOW = datetime(2026, 12, 2, 4, 0, tzinfo=UTC)


class FakeClock:
    def __init__(self) -> None:
        self.seconds = 0.0

    def now(self) -> datetime:
        return NOW + timedelta(seconds=self.seconds)

    def monotonic(self) -> float:
        return self.seconds


class FakeSource:
    def __init__(
        self, latest: BackupRef | NoBackupFound | Exception, clock: FakeClock, download: float
    ) -> None:
        self._latest = latest
        self._clock = clock
        self._download = download

    def describe(self) -> str:
        return "fake"

    def latest(self) -> BackupRef | NoBackupFound:
        if isinstance(self._latest, Exception):
            raise self._latest
        return self._latest

    def fetch(self, ref: BackupRef, dest_dir: Path) -> Path:
        self._clock.seconds += self._download
        path = dest_dir / ref.name
        path.write_bytes(b"PGDMP")
        return path


class FakeEngine:
    def __init__(self, outcome: Exception | None, warnings: tuple[str, ...] = ()) -> None:
        self.outcome = outcome
        self.warnings = warnings
        self.timeouts: list[timedelta | None] = []

    @contextmanager
    def restore(
        self,
        backup: Path,
        *,
        backup_format: str,
        target: str,
        run_id: str,
        timeout: timedelta | None = None,
    ) -> Iterator[RestoredDatabase]:
        self.timeouts.append(timeout)
        if self.outcome is not None:
            raise self.outcome
        yield RestoredDatabase(
            "127.0.0.1",
            5432,
            "shop",
            "postgres",
            SecretStr("pw"),
            "17.12",
            "custom",
            timedelta(seconds=7),
            self.warnings,
        )


@contextmanager
def _no_connection(_database: RestoredDatabase) -> Iterator[Any]:
    yield object()


def _target(name: str = "shop", **settings: Any) -> Target:
    return Target.model_validate(
        {
            "name": name,
            "source": {"type": "local", "path": "/b", "pattern": "*.dump"},
            "restore": {"timeout": "10m"},
            **settings,
        }
    )


BACKUP = BackupRef("shop.dump", 1000, NOW - timedelta(hours=2), "/b/shop.dump")


def _runner(
    tmp_path: Path,
    *,
    latest: BackupRef | NoBackupFound | Exception = BACKUP,
    engine: FakeEngine | None = None,
    checks: list[AssertionResult] | None = None,
    download: float = 1.0,
    monkeypatch: pytest.MonkeyPatch | None = None,
    state: StateStore | None = None,
) -> tuple[Runner, FakeEngine]:
    clock = FakeClock()
    engine = engine or FakeEngine(None)
    if monkeypatch is not None:
        monkeypatch.setattr(
            "restorecheck.runner.database_checks", lambda *_args, **_kwargs: list(checks or [])
        )

    @contextmanager
    def workspace() -> Iterator[Path]:
        directory = tmp_path / "work"
        directory.mkdir(exist_ok=True)
        yield directory

    runner = Runner(
        clock=clock,
        state=state or StateStore.disabled(),
        open_source=lambda _config: FakeSource(latest, clock, download),
        open_engine=lambda _config: engine,
        connect=_no_connection,
        workspace=workspace,
        new_run_id=lambda: "run-1",
    )
    return runner, engine


def _failed(name: str) -> AssertionResult:
    return AssertionResult(name, "failed", "1", ">= 10")


def _errored(name: str) -> AssertionResult:
    return AssertionResult(name, "error", None, "true", "did not finish within 5m")


Case = tuple[dict[str, Any], str, ExitCode]


@pytest.mark.parametrize(
    ("setup", "status", "exit_code"),
    [
        ({}, "passed", ExitCode.OK),
        ({"checks": [_failed("tables.orders.min_rows")]}, "failed", ExitCode.CHECK_FAILED),
        ({"checks": [_errored("sql.slow")]}, "error", ExitCode.INFRASTRUCTURE_ERROR),
        (
            {"checks": [_errored("sql.slow"), _failed("min_tables")]},
            "failed",
            ExitCode.CHECK_FAILED,
        ),
        ({"latest": NoBackupFound("/b matching *.dump")}, "failed", ExitCode.CHECK_FAILED),
        ({"latest": SourceError("access denied")}, "error", ExitCode.INFRASTRUCTURE_ERROR),
        (
            {"engine": FakeEngine(RestoreError("the backup could not be restored: x"))},
            "failed",
            ExitCode.CHECK_FAILED,
        ),
        (
            {"engine": FakeEngine(EngineError("Docker is not reachable"))},
            "error",
            ExitCode.INFRASTRUCTURE_ERROR,
        ),
        (
            {"engine": FakeEngine(RunTimeoutError("did not finish"))},
            "error",
            ExitCode.INFRASTRUCTURE_ERROR,
        ),
        ({"latest": ValueError("bug")}, "error", ExitCode.INFRASTRUCTURE_ERROR),
    ],
)
def test_exit_code_matrix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    setup: dict[str, Any],
    status: str,
    exit_code: ExitCode,
) -> None:
    runner, _engine = _runner(tmp_path, monkeypatch=monkeypatch, **setup)
    run = runner.run([_target()])
    [target] = run.targets
    assert target.status == status
    assert run.exit_code is exit_code
    assert run.run_id == "run-1"


def test_passing_target_records_everything(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    engine = FakeEngine(None, warnings=('role "x" does not exist',))
    runner, _ = _runner(tmp_path, engine=engine, monkeypatch=monkeypatch)
    [target] = runner.run([_target(assertions={"max_backup_age": "26h"})]).targets
    assert [result.name for result in target.assertions] == [
        "backup_found",
        "max_backup_age",
        "restore_succeeded",
    ]
    assert target.backup == BACKUP
    assert target.restore_duration == timedelta(seconds=7)
    assert target.warnings == ('role "x" does not exist',)
    assert target.error is None


def test_failed_restore_keeps_the_backup_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = FakeEngine(RestoreError("the backup could not be restored: syntax error"))
    runner, _ = _runner(tmp_path, engine=engine, monkeypatch=monkeypatch, checks=[_failed("never")])
    [target] = runner.run([_target(assertions={"min_backup_size": "10MB"})]).targets
    assert [(r.name, r.status) for r in target.assertions] == [
        ("backup_found", "passed"),
        ("min_backup_size", "failed"),
        ("restore_succeeded", "failed"),
    ]


def test_missing_backup_stops_before_the_restore(tmp_path: Path) -> None:
    engine = FakeEngine(None)
    runner, _ = _runner(tmp_path, latest=NoBackupFound("/b matching *.dump"), engine=engine)
    [target] = runner.run([_target()]).targets
    assert [(r.name, r.status) for r in target.assertions] == [("backup_found", "failed")]
    assert engine.timeouts == []


def test_error_keeps_what_was_found(tmp_path: Path) -> None:
    runner, _ = _runner(tmp_path, engine=FakeEngine(EngineError("Docker is not reachable")))
    [target] = runner.run([_target()]).targets
    assert target.error == "Docker is not reachable"
    assert target.backup == BACKUP
    assert [r.name for r in target.assertions] == ["backup_found"]


def test_download_time_counts_against_the_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, engine = _runner(tmp_path, download=120, monkeypatch=monkeypatch)
    runner.run([_target()])
    assert engine.timeouts == [timedelta(minutes=8)]


def test_download_that_uses_up_the_timeout(tmp_path: Path) -> None:
    runner, engine = _runner(tmp_path, download=601)
    [target] = runner.run([_target()]).targets
    assert target.status == "error"
    assert target.error == "the download used up the timeout of 0:10:00"
    assert engine.timeouts == []


def test_one_target_does_not_stop_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, _ = _runner(tmp_path, latest=SourceError("access denied"), monkeypatch=monkeypatch)
    run = runner.run([_target("a"), _target("b")])
    assert [target.target for target in run.targets] == ["a", "b"]


def test_fail_fast_stops_after_the_first_bad_target(tmp_path: Path) -> None:
    runner, _ = _runner(tmp_path, latest=SourceError("access denied"))
    run = runner.run([_target("a"), _target("b")], fail_fast=True)
    assert [target.target for target in run.targets] == ["a"]


def test_results_are_written_to_the_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = StateStore.load(tmp_path / "state.json")
    runner, _ = _runner(tmp_path, monkeypatch=monkeypatch, state=store)
    runner.run([_target()])
    assert StateStore.load(tmp_path / "state.json").last_success_size("shop") == 1000


def test_size_drop_uses_the_last_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = StateStore.load(tmp_path / "state.json")
    runner, _ = _runner(tmp_path, monkeypatch=monkeypatch, state=store)
    runner.run([_target()])
    smaller = BackupRef("shop.dump", 100, NOW, "/b/shop.dump")
    runner_2, _ = _runner(tmp_path, latest=smaller, monkeypatch=monkeypatch, state=store)
    [target] = runner_2.run([_target(assertions={"max_size_drop_percent": 50})]).targets
    drop = next(result for result in target.assertions if result.name == "max_size_drop_percent")
    assert (drop.status, drop.observed) == ("failed", "90.0%")
    assert target.status == "failed"


def test_no_targets_is_a_pass(tmp_path: Path) -> None:
    runner, _ = _runner(tmp_path)
    run = runner.run([])
    assert (run.targets, run.exit_code) == ((), ExitCode.OK)


Factory = Callable[..., Any]


def test_a_cancelled_run_is_neither_recorded_nor_reported(tmp_path: Path) -> None:
    store = StateStore.load(tmp_path / "state.json")
    # The containers were removed from outside, so the restore fails with a Docker error.
    engine = FakeEngine(EngineError("Docker failed during the restore (NotFound)"))
    runner, _ = _runner(tmp_path, engine=engine, state=store)
    runner = replace(runner, cancelled=lambda: True)
    result = runner.run([_target(), _target("wiki")])
    assert result.targets == ()
    assert store.get("shop") is None
    assert not (tmp_path / "state.json").exists()
