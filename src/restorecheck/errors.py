"""Domain exceptions and the exit codes of ``restorecheck run`` (SPEC §3).

Every failure the tool reports is one of these exceptions, and each one maps to an exit code so that
cron, CI and Kubernetes can act on the result without parsing output:

- 1: a check ran and failed, so the backup is proven bad;
- 2: the configuration is invalid and nothing ran;
- 3: the verification itself could not be performed (Docker unreachable, S3 down, timeout).
  The backup may be fine; the verification is not.
"""

from collections.abc import Iterable
from enum import IntEnum
from typing import ClassVar, Final


class ExitCode(IntEnum):
    """Process exit codes of ``restorecheck run`` (SPEC §3)."""

    OK = 0
    CHECK_FAILED = 1
    CONFIG_ERROR = 2
    INFRASTRUCTURE_ERROR = 3


class RestorecheckError(Exception):
    """Base class of all domain errors.

    An error without a more specific class means the verification could not be completed. It maps
    to the infrastructure exit code because reporting the backup as bad (1) or good (0) would be a
    guess.
    """

    exit_code: ClassVar[ExitCode] = ExitCode.INFRASTRUCTURE_ERROR


class ConfigError(RestorecheckError):
    """The configuration is invalid; nothing was run."""

    exit_code = ExitCode.CONFIG_ERROR


class InfrastructureError(RestorecheckError):
    """The check could not be performed. This says nothing about the backup itself."""

    exit_code = ExitCode.INFRASTRUCTURE_ERROR


class SourceError(InfrastructureError):
    """The backup source could not be read: S3 unreachable, access denied, unreadable directory.

    A source that is readable but holds no matching backup raises `BackupNotFound` instead.
    """


class EngineError(InfrastructureError):
    """The restore environment failed: Docker unreachable, container did not start or become ready.

    A backup that the database rejects raises `RestoreError` instead.
    """


class RunTimeoutError(InfrastructureError):
    """A target (download, restore and checks together) exceeded its timeout (SPEC §6)."""


# The name states the outcome the exit code reports ("a check failed"), so it has no Error suffix.
class CheckFailed(RestorecheckError):  # noqa: N818
    """A check ran and failed: the backup is proven bad."""

    exit_code = ExitCode.CHECK_FAILED


class BackupNotFound(CheckFailed):
    """No backup matches the source pattern.

    This is a failed check, not an infrastructure error: "there is no backup" is the worst possible
    backup state (SPEC §5).
    """


class RestoreError(CheckFailed):
    """The backup itself could not be restored: pg_restore or psql reported real errors (SPEC §6).

    This fails the implicit ``restore_succeeded`` check (SPEC §7). Failures of the restore
    environment raise `EngineError` instead.
    """


# Most important first. A proven bad backup outranks everything (SPEC §3: if both 1 and 3 happen,
# exit 1). A configuration error outranks an infrastructure error because only a human can fix it.
_PRECEDENCE: Final[tuple[ExitCode, ...]] = (
    ExitCode.CHECK_FAILED,
    ExitCode.CONFIG_ERROR,
    ExitCode.INFRASTRUCTURE_ERROR,
)


def exit_code_for(error: BaseException) -> ExitCode:
    """Return the exit code a run must end with after ``error``."""
    if isinstance(error, RestorecheckError):
        return error.exit_code
    # An unexpected exception means the verification did not complete, which is exactly what the
    # infrastructure code reports.
    return ExitCode.INFRASTRUCTURE_ERROR


def combine_exit_codes(codes: Iterable[ExitCode]) -> ExitCode:
    """Reduce the exit codes of several targets to the exit code of the whole run."""
    seen = set(codes)
    for code in _PRECEDENCE:
        if code in seen:
            return code
    return ExitCode.OK
