"""Scheduling for daemon mode (SPEC §9).

Pure logic, without threads or sleeping, so it can be tested with any clock: which targets are due
at a given moment and how long the daemon may wait until the next one. Missed runs are not made up
for: a target whose schedule passed several times (the host slept, a run took long) runs once, and
the skipped occurrences are logged.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import structlog
from croniter import croniter

from restorecheck.config import Target
from restorecheck.errors import ConfigError

_log = structlog.get_logger(__name__)

# The daemon wakes up at least this often, to notice stop and reload requests and clock jumps.
MAX_WAIT: Final = timedelta(seconds=60)
# Counting missed runs stops here; the exact number of a very long gap does not matter.
_MISSED_LIMIT: Final = 10_000


def schedule_timezone(environ: Mapping[str, str]) -> ZoneInfo:
    """The time zone schedules are read in: ``TZ`` (as in ``Europe/Berlin``), default UTC."""
    # POSIX allows a leading colon, e.g. TZ=:Europe/Berlin.
    name = (environ.get("TZ") or "UTC").removeprefix(":")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ConfigError(f"unknown time zone in TZ: {name}") from None


def next_run(expression: str, after: datetime, tz: ZoneInfo) -> datetime:
    """The first moment strictly after ``after`` that matches ``expression`` in ``tz``."""
    following = croniter(expression, after.astimezone(tz)).get_next(datetime)
    return following.astimezone(after.tzinfo)


@dataclass
class _Entry:
    target: Target
    schedule: str
    next_at: datetime


class Scheduler:
    """The next run of every target that has a schedule."""

    def __init__(self, targets: Sequence[Target], tz: ZoneInfo, now: datetime) -> None:
        self._tz = tz
        self._entries: dict[str, _Entry] = {}
        self.replace(targets, now)

    def replace(self, targets: Sequence[Target], now: datetime) -> None:
        """Take a new set of targets, e.g. after a reload.

        Targets whose schedule did not change keep their next run.
        """
        entries: dict[str, _Entry] = {}
        for target in targets:
            if target.schedule is None:
                continue
            previous = self._entries.get(target.name)
            if previous is not None and previous.schedule == target.schedule:
                entries[target.name] = _Entry(target, target.schedule, previous.next_at)
            else:
                first = next_run(target.schedule, now, self._tz)
                entries[target.name] = _Entry(target, target.schedule, first)
        self._entries = entries

    def next_runs(self) -> dict[str, datetime]:
        return {name: entry.next_at for name, entry in self._entries.items()}

    def due(self, now: datetime) -> list[Target]:
        """Targets whose next run has come; each one is due once, however many runs it missed."""
        due: list[Target] = []
        for entry in self._entries.values():
            if now < entry.next_at:
                continue
            schedule = entry.schedule
            following = next_run(schedule, entry.next_at, self._tz)
            missed = 0
            while following <= now and missed < _MISSED_LIMIT:
                missed += 1
                following = next_run(schedule, following, self._tz)
            if missed:
                _log.warning(
                    "missed scheduled runs, running once", target=entry.target.name, missed=missed
                )
            entry.next_at = following if following > now else next_run(schedule, now, self._tz)
            due.append(entry.target)
        return due

    def seconds_until_next(self, now: datetime) -> float:
        """How long the daemon may sleep: until the next run, at most `MAX_WAIT`."""
        if not self._entries:
            return MAX_WAIT.total_seconds()
        soonest = min(entry.next_at for entry in self._entries.values())
        wait = (soonest - now).total_seconds()
        return min(max(wait, 0.0), MAX_WAIT.total_seconds())
