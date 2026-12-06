"""Prometheus metrics (SPEC §8).

Metrics live in a registry of their own, without the process and platform collectors, so a textfile
or a Pushgateway group contains restorecheck's metrics only. ``run`` writes a node_exporter textfile
and/or pushes to a Pushgateway (one group per target); ``serve`` exposes the same registry.
"""

import base64
import threading
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit, urlunsplit

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, write_to_textfile
from prometheus_client.exposition import default_handler, push_to_gateway
from prometheus_client.metrics_core import Metric
from pydantic import SecretStr

from restorecheck import __version__
from restorecheck.checks.results import Status, TargetResult
from restorecheck.state import TargetState

STATUSES: Final = ("passed", "failed", "error")
PUSH_JOB: Final = "restorecheck"
PUSH_TIMEOUT: Final = 10.0
# Restores take from seconds to hours.
DURATION_BUCKETS: Final = (30, 60, 120, 300, 600, 1200, 1800, 3600, 7200)

# prometheus_client's handler signature; Callable[[], None] is what it returns.
Handler = Callable[[str, str, float | None, list[tuple[str, str]], bytes], Callable[[], None]]


class _Registry(CollectorRegistry):
    """A registry without prometheus_client's ``*_created`` series, collected consistently.

    The created series hold the time a counter or histogram was created: in a one-shot ``run``
    that is just the process start, and SPEC §8 lists the exact series restorecheck exposes.
    Filtering here keeps the library's process-wide settings untouched. Collecting under the lock
    that recording takes means a scrape never sees half of a result, e.g. two statuses set to 1.
    """

    def __init__(self, record_lock: threading.Lock) -> None:
        super().__init__(auto_describe=True)
        self._record_lock = record_lock

    def collect(self) -> Iterator[Metric]:
        with self._record_lock:
            metrics = list(super().collect())
        for metric in metrics:
            metric.samples = [s for s in metric.samples if not s.name.endswith("_created")]
            yield metric


class RunMetrics:
    """The metric set of SPEC §8 in a registry of its own.

    In ``serve`` several workers record results into one instance, so recording is serialised.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.registry: CollectorRegistry = _Registry(self._lock)
        registry = self.registry
        self.last_run_timestamp = Gauge(
            "restorecheck_last_run_timestamp_seconds",
            "When the last verification of the target finished.",
            ["target"],
            registry=registry,
        )
        self.last_run_success = Gauge(
            "restorecheck_last_run_success",
            "1 if the last verification of the target passed, else 0.",
            ["target"],
            registry=registry,
        )
        self.last_success_timestamp = Gauge(
            "restorecheck_last_success_timestamp_seconds",
            "When the target last passed (needs the state file across runs).",
            ["target"],
            registry=registry,
        )
        self.last_run_status = Gauge(
            "restorecheck_last_run_status",
            "Status of the last verification, one series per status set to 1 or 0.",
            ["target", "status"],
            registry=registry,
        )
        self.backup_age = Gauge(
            "restorecheck_backup_age_seconds",
            "Age of the newest backup when it was verified.",
            ["target"],
            registry=registry,
        )
        self.backup_size = Gauge(
            "restorecheck_backup_size_bytes",
            "Size of the newest backup.",
            ["target"],
            registry=registry,
        )
        self.restore_duration = Gauge(
            "restorecheck_restore_duration_seconds",
            "How long the last restore took.",
            ["target"],
            registry=registry,
        )
        self.run_duration = Histogram(
            "restorecheck_run_duration_seconds",
            "How long verifications of the target take, from download to clean-up.",
            ["target"],
            buckets=DURATION_BUCKETS,
            registry=registry,
        )
        self.assertion_success = Gauge(
            "restorecheck_assertion_success",
            "1 if the check passed in the last verification, else 0.",
            ["target", "assertion"],
            registry=registry,
        )
        self.runs = Counter(
            "restorecheck_runs",
            "Verifications by result.",
            ["target", "result"],
            registry=registry,
        )
        self.build_info = Gauge(
            "restorecheck_build_info",
            "Always 1; the version label tells which restorecheck produced the metrics.",
            ["version"],
            registry=registry,
        )
        self.notification_errors = Counter(
            "restorecheck_notification_errors",
            "Notifications that could not be delivered.",
            ["channel"],
            registry=registry,
        )
        self.build_info.labels(version=__version__).set(1)
        self._assertions: dict[str, set[str]] = {}

    def record(self, result: TargetResult) -> None:
        with self._lock:
            self._record(result)

    def forget(self, target: str) -> None:
        """Drop every series of a target that is no longer configured, so it stops alerting."""
        with self._lock:
            self._assertions.pop(target, None)
            for metric in (
                self.last_run_timestamp,
                self.last_run_success,
                self.last_success_timestamp,
                self.last_run_status,
                self.backup_age,
                self.backup_size,
                self.restore_duration,
                self.run_duration,
                self.assertion_success,
                self.runs,
            ):
                metric.remove_by_labels({"target": target})

    def seed(self, target: str, state: TargetState) -> None:
        """Show what the state file knows about a target until it runs again.

        A restarted ``serve`` would otherwise export nothing for a target until its next scheduled
        run, up to a day later, and alerts on the age of the last run would misfire. Durations,
        the backup age and the checks are not in the state file and appear after the next run.
        """
        with self._lock:
            success_at = state.last_success.at if state.last_success else None
            self._set_last_run(target, state.last_status, state.last_run_at, success_at)
            if state.last_backup is not None:
                self.backup_size.labels(target).set(state.last_backup.size)

    def _set_last_run(
        self, target: str, status: Status, finished_at: datetime, success_at: datetime | None
    ) -> None:
        self.last_run_timestamp.labels(target).set(finished_at.timestamp())
        self.last_run_success.labels(target).set(1 if status == "passed" else 0)
        if success_at is not None:
            self.last_success_timestamp.labels(target).set(success_at.timestamp())
        for name in STATUSES:
            self.last_run_status.labels(target, name).set(1 if status == name else 0)

    def _record(self, result: TargetResult) -> None:
        target = result.target
        self._set_last_run(target, result.status, result.finished_at, result.last_success_at)
        if result.backup is not None:
            age = result.started_at - result.backup.modified_at
            self.backup_age.labels(target).set(age.total_seconds())
            self.backup_size.labels(target).set(result.backup.size)
        if result.restore_duration is not None:
            self.restore_duration.labels(target).set(result.restore_duration.total_seconds())
        self.run_duration.labels(target).observe(
            (result.finished_at - result.started_at).total_seconds()
        )
        # Checks removed from the configuration must not keep reporting their last value.
        for name in self._assertions.pop(target, set()):
            self.assertion_success.remove(target, name)
        self._assertions[target] = {check.name for check in result.assertions}
        for check in result.assertions:
            self.assertion_success.labels(target, check.name).set(1 if check.passed else 0)
        self.runs.labels(target, result.status).inc()

    def notification_failed(self, channel: str) -> None:
        self.notification_errors.labels(channel).inc()


def write_textfile(metrics: RunMetrics, path: Path) -> None:
    """Write the node_exporter textfile; it is written to a temporary file and renamed."""
    write_to_textfile(str(path), metrics.registry)


def push(
    url: SecretStr,
    results: Iterable[TargetResult],
    *,
    handler: Handler = default_handler,
) -> None:
    """Push one group per target (job ``restorecheck``, grouping key ``target``).

    Each group replaces the previous push for its target. Credentials in the URL become a Basic
    authorization header instead of travelling in the URL. Raises `OSError` on failure.
    """
    gateway, authorization = _split_credentials(url.get_secret_value())

    # prometheus_client calls the handler with these keyword arguments.
    def authorized(
        url: str,
        method: str,
        timeout: float | None,
        headers: list[tuple[str, str]],
        data: bytes,
    ) -> Callable[[], None]:
        extra = [("Authorization", authorization)] if authorization else []
        return handler(url, method, timeout, [*headers, *extra], data)

    for result in results:
        metrics = RunMetrics()
        metrics.record(result)
        push_to_gateway(
            gateway,
            job=PUSH_JOB,
            grouping_key={"target": result.target},
            registry=metrics.registry,
            timeout=PUSH_TIMEOUT,
            handler=authorized,
        )


def _split_credentials(url: str) -> tuple[str, str | None]:
    parts = urlsplit(url)
    if parts.username is None and parts.password is None:
        return url, None
    host = parts.hostname or ""
    netloc = f"{host}:{parts.port}" if parts.port else host
    token = base64.b64encode(f"{parts.username or ''}:{parts.password or ''}".encode()).decode()
    return urlunsplit(parts._replace(netloc=netloc)), f"Basic {token}"
