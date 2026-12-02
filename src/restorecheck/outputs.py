"""Everything a run produces besides its exit code: report file, notifications, metrics (SPEC §8).

Each output is independent: a failure is logged and the remaining outputs still run, and none of
them changes the exit code. Notifications go before the metrics so that their failures are counted
in the exported metrics.
"""

import time
from collections.abc import Callable
from pathlib import Path
from urllib.error import URLError

import structlog

from restorecheck.checks.results import RunResult
from restorecheck.config import RestorecheckConfig
from restorecheck.metrics import RunMetrics, push, write_textfile
from restorecheck.notify import send_notifications
from restorecheck.report import write_report

_log = structlog.get_logger(__name__)


def publish(
    config: RestorecheckConfig,
    run: RunResult,
    *,
    metrics: RunMetrics | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> RunMetrics:
    """Write, send and export the outcome of ``run``; returns the metrics it recorded."""
    metrics = metrics or RunMetrics()
    for result in run.targets:
        metrics.record(result)

    if config.report is not None:
        path = Path(config.report.json_path)
        try:
            write_report(run, path)
        except OSError as exc:
            _log.error("could not write the report", path=str(path), error=exc.strerror)

    send_notifications(
        config.notifications,
        run,
        metrics,
        state_enabled=config.state is not None,
        sleep=sleep,
    )

    if config.metrics.textfile is not None:
        path = Path(config.metrics.textfile)
        try:
            write_textfile(metrics, path)
        except OSError as exc:
            _log.error("could not write the metrics textfile", path=str(path), error=exc.strerror)

    if config.metrics.pushgateway is not None and run.targets:
        try:
            push(config.metrics.pushgateway, run.targets)
        except (OSError, URLError) as exc:
            # The URL may carry credentials; the error class says enough.
            _log.error("could not push metrics to the Pushgateway", error=type(exc).__name__)
    return metrics
