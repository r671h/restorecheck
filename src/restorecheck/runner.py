"""Running targets: find, fetch, restore, check, clean up (SPEC §3, §5 to §7).

Targets run one after another under one run id. A target that cannot be verified (exit 3) or
turns out bad (exit 1) never stops the others, unless ``fail_fast`` asks for it. Every collaborator
(clock, sources, engines, the database connection, the work directory) is passed in, so the whole
flow is testable without Docker.
"""

import uuid
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path

import structlog

from restorecheck.checks.backup import backup_checks, backup_found
from restorecheck.checks.database import (
    Connection,
    connect,
    database_checks,
    restore_failed,
    restore_succeeded,
)
from restorecheck.checks.results import AssertionResult, RunResult, TargetResult, target_status
from restorecheck.clock import Clock
from restorecheck.config import DockerRestore, ExternalRestore, LocalSource, S3Source, Target
from restorecheck.errors import RestorecheckError, RestoreError, RunTimeoutError
from restorecheck.restore import RestoredDatabase, RestoreEngine, open_engine
from restorecheck.sources import BackupRef, BackupSource, NoBackupFound, open_source
from restorecheck.state import StateStore
from restorecheck.workspace import private_directory

_log = structlog.get_logger(__name__)

SourceFactory = Callable[[LocalSource | S3Source], BackupSource]
EngineFactory = Callable[[DockerRestore | ExternalRestore], RestoreEngine]
ConnectionFactory = Callable[[RestoredDatabase], AbstractContextManager[Connection]]
WorkspaceFactory = Callable[[], AbstractContextManager[Path]]


@dataclass
class Runner:
    clock: Clock
    state: StateStore
    open_source: SourceFactory = open_source
    open_engine: EngineFactory = open_engine
    connect: ConnectionFactory = connect
    workspace: WorkspaceFactory = private_directory
    new_run_id: Callable[[], str] = field(default=lambda: uuid.uuid4().hex)
    # True once the run was stopped from outside, e.g. serve removing the containers of restores
    # still running when its shutdown grace period ends.
    cancelled: Callable[[], bool] = field(default=lambda: False)

    def run(self, targets: Sequence[Target], *, fail_fast: bool = False) -> RunResult:
        run_id = self.new_run_id()
        started_at = self.clock.now()
        _log.info("run started", run_id=run_id, targets=[target.name for target in targets])
        results: list[TargetResult] = []
        for target in targets:
            previous = self.state.get(target.name)
            result = self._run_target(target, run_id)
            if self.cancelled():
                # The outcome of a stopped restore says nothing about the backup: recording it
                # would turn a restart into a failed verification.
                _log.warning("run cancelled, its result is discarded", target=target.name)
                break
            self.state.record(result)
            recorded = self.state.get(target.name)
            result = replace(
                result,
                previous_status=previous.last_status if previous else None,
                last_success_at=recorded.last_success.at
                if recorded and recorded.last_success
                else None,
            )
            results.append(result)
            if fail_fast and result.status != "passed":
                _log.info("stopping after a target that did not pass", target=target.name)
                break
        run = RunResult(run_id, started_at, self.clock.now(), tuple(results))
        _log.info("run finished", run_id=run_id, exit_code=int(run.exit_code))
        return run

    def _run_target(self, target: Target, run_id: str) -> TargetResult:
        log = _log.bind(target=target.name, run_id=run_id)
        started_at = self.clock.now()
        progress = _Progress()
        try:
            self._verify(target, run_id, progress)
        except RestorecheckError as exc:
            progress.error = str(exc)
            # An expected outcome with a clear message: no traceback.
            log.error("target could not be verified", error=progress.error)  # noqa: TRY400
        except Exception as exc:
            # A bug must not stop the other targets, and the target must still report exit 3.
            progress.error = f"unexpected error ({type(exc).__name__})"
            log.exception("unexpected error while verifying the target")
        assertions = tuple(progress.assertions)
        status = target_status(assertions, progress.error)
        log.info("target finished", status=status)
        return TargetResult(
            target=target.name,
            status=status,
            started_at=started_at,
            finished_at=self.clock.now(),
            backup=progress.backup,
            restore_duration=progress.restore_duration,
            warnings=progress.warnings,
            assertions=assertions,
            error=progress.error,
        )

    def _verify(self, target: Target, run_id: str, progress: "_Progress") -> None:
        started = self.clock.monotonic()
        with self.workspace() as workdir:
            source = self.open_source(target.source)
            found = source.latest()
            progress.assertions.append(backup_found(found))
            if isinstance(found, NoBackupFound):
                return
            progress.backup = found
            progress.assertions += backup_checks(
                found,
                target.assertions,
                now=self.clock.now(),
                previous_size=self.state.last_success_size(target.name),
                state_enabled=self.state.enabled,
            )
            path = source.fetch(found, workdir)
            # The download counts against the target's timeout, like restore and checks.
            remaining = target.restore.timeout - timedelta(seconds=self.clock.monotonic() - started)
            if remaining <= timedelta(0):
                msg = f"the download used up the timeout of {target.restore.timeout}"
                raise RunTimeoutError(msg)
            self._restore_and_check(target, run_id, path, remaining, progress)

    def _restore_and_check(
        self,
        target: Target,
        run_id: str,
        path: Path,
        remaining: timedelta,
        progress: "_Progress",
    ) -> None:
        engine = self.open_engine(target.restore)
        try:
            with engine.restore(
                path,
                backup_format=target.format,
                target=target.name,
                run_id=run_id,
                timeout=remaining,
            ) as database:
                progress.warnings = database.warnings
                progress.restore_duration = database.duration
                progress.assertions.append(restore_succeeded(database.warnings))
                with self.connect(database) as connection:
                    progress.assertions += database_checks(
                        connection, target.assertions, now=self.clock.now()
                    )
        except RestoreError as exc:
            # The backup itself is bad; nothing can be checked in a database that was not restored.
            progress.assertions.append(restore_failed(str(exc)))


@dataclass
class _Progress:
    """What is known about a target so far; kept when a later step fails."""

    assertions: list[AssertionResult] = field(default_factory=list)
    backup: BackupRef | None = None
    restore_duration: timedelta | None = None
    warnings: tuple[str, ...] = ()
    error: str | None = None
