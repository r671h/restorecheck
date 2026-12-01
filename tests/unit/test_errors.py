import pytest

from restorecheck.errors import (
    BackupNotFound,
    CheckFailed,
    ConfigError,
    EngineError,
    ExitCode,
    InfrastructureError,
    RestorecheckError,
    RestoreError,
    RunTimeoutError,
    SourceError,
    combine_exit_codes,
    exit_code_for,
)


def test_exit_code_values_match_spec() -> None:
    assert {code.name: int(code) for code in ExitCode} == {
        "OK": 0,
        "CHECK_FAILED": 1,
        "CONFIG_ERROR": 2,
        "INFRASTRUCTURE_ERROR": 3,
    }


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ConfigError("unknown key targets[0].sorce"), ExitCode.CONFIG_ERROR),
        (CheckFailed("min_tables: 3 < 10"), ExitCode.CHECK_FAILED),
        (BackupNotFound("no object matches shop-*.dump"), ExitCode.CHECK_FAILED),
        (RestoreError("pg_restore: invalid input file"), ExitCode.CHECK_FAILED),
        (InfrastructureError("unexpected state"), ExitCode.INFRASTRUCTURE_ERROR),
        (SourceError("S3 access denied"), ExitCode.INFRASTRUCTURE_ERROR),
        (EngineError("Docker daemon unreachable"), ExitCode.INFRASTRUCTURE_ERROR),
        (RunTimeoutError("target exceeded 30m"), ExitCode.INFRASTRUCTURE_ERROR),
        (RestorecheckError("unclassified"), ExitCode.INFRASTRUCTURE_ERROR),
    ],
)
def test_domain_errors_map_to_spec_exit_codes(error: RestorecheckError, expected: ExitCode) -> None:
    assert exit_code_for(error) is expected
    assert error.exit_code is expected


def test_unexpected_exception_means_verification_was_not_performed() -> None:
    assert exit_code_for(ValueError("bug")) is ExitCode.INFRASTRUCTURE_ERROR


def test_missing_backup_and_bad_restore_are_check_failures_not_infrastructure() -> None:
    # A missing or unrestorable backup is proof of a bad backup, never "could not verify".
    assert issubclass(BackupNotFound, CheckFailed)
    assert issubclass(RestoreError, CheckFailed)
    assert not issubclass(BackupNotFound, InfrastructureError)
    assert not issubclass(RestoreError, InfrastructureError)


@pytest.mark.parametrize(
    ("codes", "expected"),
    [
        ([], ExitCode.OK),
        ([ExitCode.OK, ExitCode.OK], ExitCode.OK),
        ([ExitCode.OK, ExitCode.INFRASTRUCTURE_ERROR], ExitCode.INFRASTRUCTURE_ERROR),
        ([ExitCode.OK, ExitCode.CHECK_FAILED], ExitCode.CHECK_FAILED),
        # SPEC §3: if both 1 and 3 happen in one run, exit 1.
        ([ExitCode.INFRASTRUCTURE_ERROR, ExitCode.CHECK_FAILED], ExitCode.CHECK_FAILED),
        ([ExitCode.CHECK_FAILED, ExitCode.INFRASTRUCTURE_ERROR], ExitCode.CHECK_FAILED),
        ([ExitCode.INFRASTRUCTURE_ERROR, ExitCode.CONFIG_ERROR], ExitCode.CONFIG_ERROR),
        ([ExitCode.CONFIG_ERROR, ExitCode.CHECK_FAILED], ExitCode.CHECK_FAILED),
    ],
)
def test_combine_exit_codes(codes: list[ExitCode], expected: ExitCode) -> None:
    assert combine_exit_codes(codes) is expected


def test_combine_exit_codes_accepts_any_iterable() -> None:
    codes = (code for code in [ExitCode.OK, ExitCode.CHECK_FAILED])
    assert combine_exit_codes(codes) is ExitCode.CHECK_FAILED
