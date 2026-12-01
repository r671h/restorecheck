"""Checks against a backup and the database restored from it (SPEC §7).

Each assertion yields its name, its outcome, the observed and expected values and a message. All
configured assertions run even if one fails; SQL runs in a read-only transaction with a statement
timeout. No database check runs after a failed restore.
"""

from restorecheck.checks.results import AssertionResult, RunResult, TargetResult

__all__ = ["AssertionResult", "RunResult", "TargetResult"]
