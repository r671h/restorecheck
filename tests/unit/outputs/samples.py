"""Run results shared by the output tests."""

from datetime import UTC, datetime, timedelta

from restorecheck.checks.results import AssertionResult, RunResult, TargetResult
from restorecheck.sources import BackupRef

T0 = datetime(2026, 12, 2, 4, 0, tzinfo=UTC)

PASSED = TargetResult(
    target="shop",
    status="passed",
    started_at=T0,
    finished_at=T0 + timedelta(seconds=55),
    backup=BackupRef("shop.dump", 12 * 1024**2, T0 - timedelta(hours=3), "/backups/shop.dump"),
    restore_duration=timedelta(seconds=41),
    assertions=(
        AssertionResult("backup_found", "passed", "shop.dump", "a matching backup"),
        AssertionResult("tables.orders.min_rows", "passed", "1000", ">= 1000"),
    ),
    previous_status="failed",
    last_success_at=T0 + timedelta(seconds=55),
)
FAILED = TargetResult(
    target="billing",
    status="failed",
    started_at=T0,
    finished_at=T0 + timedelta(seconds=30),
    backup=BackupRef("billing.dump", 5 * 1024**2, T0 - timedelta(days=2), "s3://b/billing.dump"),
    restore_duration=timedelta(seconds=20),
    assertions=(
        AssertionResult("backup_found", "passed", "billing.dump", "a matching backup"),
        AssertionResult("max_backup_age", "failed", "2d 0h", "<= 26h"),
        AssertionResult("sql.<no orphans>", "error", None, "true", "did not finish within 5m"),
    ),
    previous_status="failed",
    last_success_at=T0 - timedelta(days=3),
)
ERROR = TargetResult(
    target="wiki",
    status="error",
    started_at=T0,
    finished_at=T0 + timedelta(seconds=2),
    error="Docker is not reachable (DockerException) <&>",
    previous_status="passed",
)
RUN = RunResult("0123456789abcdef", T0, T0 + timedelta(minutes=2), (PASSED, FAILED, ERROR))
