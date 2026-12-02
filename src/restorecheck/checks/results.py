"""Results of checks, targets and runs."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from restorecheck.errors import ExitCode, combine_exit_codes
from restorecheck.sources import BackupRef

Status = Literal["passed", "failed", "error"]

_EXIT_CODES: dict[Status, ExitCode] = {
    "passed": ExitCode.OK,
    "failed": ExitCode.CHECK_FAILED,
    "error": ExitCode.INFRASTRUCTURE_ERROR,
}


@dataclass(frozen=True)
class AssertionResult:
    """One check. ``error`` means it could not be evaluated, which says nothing about the backup."""

    name: str
    status: Status
    observed: str | None
    expected: str | None
    message: str = ""

    @property
    def passed(self) -> bool:
        return self.status == "passed"


@dataclass(frozen=True)
class TargetResult:
    target: str
    status: Status
    started_at: datetime
    finished_at: datetime
    backup: BackupRef | None = None
    restore_duration: timedelta | None = None
    warnings: tuple[str, ...] = ()
    assertions: tuple[AssertionResult, ...] = ()
    error: str | None = None
    """Why the target could not be verified (status ``error`` without a failed check)."""
    previous_status: Status | None = None
    """The status of the previous run of this target, if the state file knows it."""
    last_success_at: datetime | None = None
    """When this target last passed, this run included, if known."""

    @property
    def exit_code(self) -> ExitCode:
        return _EXIT_CODES[self.status]


@dataclass(frozen=True)
class RunResult:
    run_id: str
    started_at: datetime
    finished_at: datetime
    targets: tuple[TargetResult, ...] = field(default_factory=tuple)

    @property
    def exit_code(self) -> ExitCode:
        """SPEC §3: 1 if any backup is proven bad, else 3 if any could not be verified, else 0."""
        return combine_exit_codes(target.exit_code for target in self.targets)


def target_status(assertions: tuple[AssertionResult, ...], error: str | None) -> Status:
    """A failed check proves a bad backup and outranks errors; errors outrank passes."""
    if any(result.status == "failed" for result in assertions):
        return "failed"
    if error is not None or any(result.status == "error" for result in assertions):
        return "error"
    return "passed"
