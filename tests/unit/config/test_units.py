from datetime import timedelta

import pytest

from restorecheck.config.units import (
    format_byte_size,
    format_duration,
    parse_byte_size,
    parse_duration,
)

KIB = 1024
MIB = 1024**2
GIB = 1024**3
TIB = 1024**4


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("30s", timedelta(seconds=30)),
        ("10m", timedelta(minutes=10)),
        ("26h", timedelta(hours=26)),
        ("7d", timedelta(days=7)),
        (" 5m ", timedelta(minutes=5)),
        ("1 h", timedelta(hours=1)),
    ],
)
def test_parse_duration(text: str, expected: timedelta) -> None:
    assert parse_duration(text) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        "30",
        "30x",
        "-5m",
        "1.5h",
        "10M",
        "m",
        "5 minutes",
        "PT30M",
        "1h30m",
        30,
        1.5,
        True,
        None,
    ],
)
def test_parse_duration_rejects_malformed_values(value: object) -> None:
    with pytest.raises(ValueError, match="invalid duration: expected a whole number and a unit"):
        parse_duration(value)


def test_zero_duration_is_rejected() -> None:
    with pytest.raises(ValueError, match="must be greater than zero"):
        parse_duration("0s")
    with pytest.raises(ValueError, match="must be greater than zero"):
        parse_duration(timedelta(0))


def test_duration_overflow_is_rejected() -> None:
    with pytest.raises(ValueError, match="too large"):
        parse_duration("999999999999999d")


def test_timedelta_passes_through() -> None:
    assert parse_duration(timedelta(minutes=3)) == timedelta(minutes=3)


def test_duration_error_does_not_repeat_the_input() -> None:
    with pytest.raises(ValueError, match="invalid duration") as error:
        parse_duration("30x-hunter2")
    assert "hunter2" not in str(error.value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (timedelta(seconds=90), "90s"),
        (timedelta(minutes=2), "2m"),
        (timedelta(minutes=30), "30m"),
        (timedelta(hours=26), "26h"),
        (timedelta(days=7), "7d"),
    ],
)
def test_format_duration_round_trips(value: timedelta, expected: str) -> None:
    assert format_duration(value) == expected
    assert parse_duration(expected) == value


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("500KB", 500 * KIB),
        ("10MB", 10 * MIB),
        ("2GB", 2 * GIB),
        ("1g", GIB),
        ("1G", GIB),
        ("2GiB", 2 * GIB),
        ("1tb", TIB),
        ("1.5g", 1610612736),
        (" 10 MB ", 10 * MIB),
        ("100", 100),
        ("100B", 100),
        (1048576, MIB),
        (0, 0),
    ],
)
def test_parse_byte_size(value: object, expected: int) -> None:
    assert parse_byte_size(value) == expected


@pytest.mark.parametrize(
    "value", ["", "MB", "10XB", "1.5.5MB", "10 M B", "-1MB", "ten", True, 1.5, None]
)
def test_parse_byte_size_rejects_malformed_values(value: object) -> None:
    with pytest.raises(ValueError, match="invalid size: expected a number of bytes"):
        parse_byte_size(value)


def test_negative_byte_count_is_rejected() -> None:
    with pytest.raises(ValueError, match="must not be negative"):
        parse_byte_size(-1)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (GIB, "1GB"),
        (500 * KIB, "500KB"),
        (10 * MIB, "10MB"),
        (TIB, "1TB"),
        (1536, "1536"),
        (0, "0"),
    ],
)
def test_format_byte_size(value: int, expected: str) -> None:
    assert format_byte_size(value) == expected
    assert parse_byte_size(expected) == value
