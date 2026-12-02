"""Notifications (SPEC §8).

After a run one message goes to every configured channel (Telegram, Slack, generic webhook), listing
the targets the ``on`` policy selects. A failed notification is logged and counted in
``restorecheck_notification_errors_total`` but never changes the exit code.
"""

import time
from collections.abc import Callable
from typing import Literal

import structlog

from restorecheck.checks.results import RunResult, TargetResult
from restorecheck.config import Notifications
from restorecheck.metrics import RunMetrics
from restorecheck.notify.channels import (
    NotificationError,
    Notifier,
    Slack,
    Telegram,
    Webhook,
    new_client,
)

_log = structlog.get_logger(__name__)

Policy = Literal["failure", "always", "change"]


def selected_targets(on: Policy, run: RunResult, *, state_enabled: bool) -> list[TargetResult]:
    """The targets a notification is about, by the ``on`` policy.

    ``change`` reports a status that differs from the previous run's, and a first run that did not
    pass. Without a state file there is no previous run, so it behaves like ``failure``.
    """
    if on == "always":
        return list(run.targets)
    if on == "change" and state_enabled:
        return [target for target in run.targets if _changed(target)]
    return [target for target in run.targets if target.status != "passed"]


def _changed(target: TargetResult) -> bool:
    if target.previous_status is None:
        return target.status != "passed"
    return target.status != target.previous_status


def notifiers(config: Notifications, sleep: Callable[[float], None]) -> list[Notifier]:
    found: list[Notifier] = []
    if config.telegram is not None:
        found.append(Telegram(config.telegram, sleep))
    if config.slack is not None:
        found.append(Slack(config.slack, sleep))
    if config.webhook is not None:
        found.append(Webhook(config.webhook, sleep))
    return found


def send_notifications(
    config: Notifications,
    run: RunResult,
    metrics: RunMetrics,
    *,
    state_enabled: bool,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Send the run's notifications; never raises."""
    channels = notifiers(config, sleep)
    if not channels:
        return
    if config.on == "change" and not state_enabled:
        _log.warning("notifications.on is change but state.path is not set: notifying on failure")
    targets = selected_targets(config.on, run, state_enabled=state_enabled)
    if not targets:
        return
    http = new_client()
    try:
        for notifier in channels:
            try:
                notifier.send(http, run, targets)
            except NotificationError as exc:
                _log.warning("notification failed", channel=notifier.channel, error=str(exc))
                metrics.notification_failed(notifier.channel)
            except Exception:  # noqa: BLE001
                # A bug in one channel must not hide the others or change the exit code.
                _log.exception("notification failed unexpectedly", channel=notifier.channel)
                metrics.notification_failed(notifier.channel)
            else:
                _log.info("notification sent", channel=notifier.channel, targets=len(targets))
    finally:
        http.close()


__all__ = ["NotificationError", "selected_targets", "send_notifications"]
