from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from structlog.testing import capture_logs

from restorecheck.errors import ConfigError
from restorecheck.scheduler import MAX_WAIT, Scheduler, next_run, schedule_timezone
from tests.unit.serve.helpers import target

UTC_ZONE = ZoneInfo("UTC")
BERLIN = ZoneInfo("Europe/Berlin")
DAILY = "0 4 * * *"


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({}, "UTC"),
        ({"TZ": ""}, "UTC"),
        ({"TZ": "Europe/Berlin"}, "Europe/Berlin"),
        ({"TZ": ":Europe/Berlin"}, "Europe/Berlin"),
    ],
)
def test_time_zone_comes_from_tz(environ: dict[str, str], expected: str) -> None:
    assert schedule_timezone(environ) == ZoneInfo(expected)


@pytest.mark.parametrize("name", ["Mars/Olympus_Mons", "../../etc/passwd"])
def test_unknown_time_zone_is_a_configuration_error(name: str) -> None:
    with pytest.raises(ConfigError, match="unknown time zone in TZ"):
        schedule_timezone({"TZ": name})


def test_next_run_is_strictly_after_the_given_moment() -> None:
    assert next_run(DAILY, at("2026-12-02T03:00"), UTC_ZONE) == at("2026-12-02T04:00")
    assert next_run(DAILY, at("2026-12-02T04:00"), UTC_ZONE) == at("2026-12-03T04:00")


def test_schedules_follow_daylight_saving_time_in_their_zone() -> None:
    # Berlin switches from UTC+1 to UTC+2 on 2026-03-29: 04:00 local moves from 03:00 to 02:00 UTC.
    before = next_run(DAILY, at("2026-03-28T00:00"), BERLIN)
    after = next_run(DAILY, before, BERLIN)
    assert (before, after) == (at("2026-03-28T03:00"), at("2026-03-29T02:00"))
    # Results stay in the zone of the moment given, so they compare with the clock.
    assert after.tzinfo == UTC


def test_targets_without_a_schedule_are_not_scheduled() -> None:
    scheduler = Scheduler([target("shop", DAILY), target("wiki")], UTC_ZONE, at("2026-12-02T03:00"))
    assert scheduler.next_runs() == {"shop": at("2026-12-02T04:00")}


def test_a_target_is_due_once_its_time_has_come() -> None:
    shop = target("shop", DAILY)
    scheduler = Scheduler([shop], UTC_ZONE, at("2026-12-02T03:00"))
    assert scheduler.due(at("2026-12-02T03:59:59")) == []
    assert scheduler.due(at("2026-12-02T04:00")) == [shop]
    assert scheduler.due(at("2026-12-02T04:00:30")) == []
    assert scheduler.next_runs() == {"shop": at("2026-12-03T04:00")}


def test_missed_runs_are_not_made_up_for() -> None:
    shop = target("shop", DAILY)
    scheduler = Scheduler([shop], UTC_ZONE, at("2026-12-02T03:00"))
    # Three daily runs passed while the host slept: the target runs once and two count as missed.
    with capture_logs() as logs:
        assert scheduler.due(at("2026-12-04T05:00")) == [shop]
    assert scheduler.next_runs() == {"shop": at("2026-12-05T04:00")}
    assert logs == [
        {
            "event": "missed scheduled runs, running once",
            "log_level": "warning",
            "target": "shop",
            "missed": 2,
        }
    ]
    assert scheduler.due(at("2026-12-04T05:01")) == []


def test_replace_keeps_the_next_run_of_unchanged_schedules() -> None:
    start = at("2026-12-02T03:00")
    scheduler = Scheduler(
        [target("shop", DAILY), target("wiki", "0 5 * * *"), target("old", DAILY)],
        UTC_ZONE,
        start,
    )
    later = at("2026-12-02T03:30")
    scheduler.replace(
        [target("shop", DAILY), target("wiki", "30 3 * * *"), target("new", "0 6 * * *")],
        later,
    )
    assert scheduler.next_runs() == {
        "shop": at("2026-12-02T04:00"),
        # A changed schedule counts from the moment of the reload.
        "wiki": at("2026-12-03T03:30"),
        "new": at("2026-12-02T06:00"),
    }


def test_the_wait_ends_at_the_next_run_and_never_exceeds_a_minute() -> None:
    scheduler = Scheduler([target("shop", DAILY)], UTC_ZONE, at("2026-12-02T03:00"))
    assert scheduler.seconds_until_next(at("2026-12-02T03:59:30")) == 30.0
    assert scheduler.seconds_until_next(at("2026-12-02T03:00")) == MAX_WAIT.total_seconds()
    assert scheduler.seconds_until_next(at("2026-12-02T04:00:10")) == 0.0
    empty = Scheduler([target("wiki")], UTC_ZONE, at("2026-12-02T03:00"))
    assert empty.seconds_until_next(at("2026-12-02T03:00")) == MAX_WAIT.total_seconds()


def test_a_long_gap_stops_counting_missed_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("restorecheck.scheduler._MISSED_LIMIT", 5)
    every_minute = target("shop", "* * * * *")
    scheduler = Scheduler([every_minute], UTC_ZONE, at("2026-01-01T00:00"))
    with capture_logs() as logs:
        assert scheduler.due(at("2026-12-01T00:00")) == [every_minute]
    assert logs[0]["missed"] == 5
    assert scheduler.next_runs() == {"shop": at("2026-12-01T00:01")}
