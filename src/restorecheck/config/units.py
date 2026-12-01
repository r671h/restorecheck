"""Duration and size values of the configuration (SPEC §4).

Durations are an integer and a lowercase unit: ``30s``, ``10m``, ``26h``, ``7d``. Sizes are
1024-based: ``500KB``, ``10MB``, ``2GB`` and the Docker style ``1g`` all work, as does a bare
integer of bytes. Error messages describe the expected format and never repeat the input, which may
have come from an environment variable.
"""

import re
from datetime import timedelta
from decimal import Decimal
from typing import Annotated, Final

from pydantic import PlainSerializer, PlainValidator, WithJsonSchema

_DURATION: Final = re.compile(r"^\s*(?P<amount>\d+)\s*(?P<unit>[smhd])\s*$")
_DURATION_UNITS: Final = {"s": 1, "m": 60, "h": 3600, "d": 86400}
DURATION_PATTERN: Final = r"^\s*\d+\s*[smhd]\s*$"

_SIZE: Final = re.compile(
    r"^\s*(?P<amount>\d+(?:\.\d+)?)\s*(?P<unit>[kmgt]?)(?P<suffix>i?b)?\s*$", re.IGNORECASE
)
_SIZE_UNITS: Final = {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}
SIZE_PATTERN: Final = r"^\s*\d+(\.\d+)?\s*([kKmMgGtT]?)([iI]?[bB])?\s*$"

_DURATION_HELP: Final = "expected a whole number and a unit s, m, h or d, e.g. 30m"
_SIZE_HELP: Final = "expected a number of bytes or a number and a unit KB, MB, GB or TB, e.g. 10MB"


def parse_duration(value: object) -> timedelta:
    """Parse ``30s`` / ``10m`` / ``26h`` / ``7d`` into a positive ``timedelta``."""
    if isinstance(value, timedelta):
        if value <= timedelta(0):
            raise ValueError("must be greater than zero")
        return value
    if not isinstance(value, str):
        raise ValueError(f"invalid duration: {_DURATION_HELP}")
    match = _DURATION.match(value)
    if match is None:
        raise ValueError(f"invalid duration: {_DURATION_HELP}")
    amount = int(match["amount"])
    if amount == 0:
        raise ValueError("must be greater than zero")
    try:
        return timedelta(seconds=amount * _DURATION_UNITS[match["unit"]])
    except OverflowError:
        raise ValueError("duration is too large") from None


def format_duration(value: timedelta) -> str:
    """Render a duration in the largest unit that represents it exactly."""
    seconds = int(value.total_seconds())
    for unit, factor in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds % factor == 0:
            return f"{seconds // factor}{unit}"
    return f"{seconds}s"


def parse_byte_size(value: object) -> int:
    """Parse a 1024-based size such as ``10MB`` or ``1g`` into a number of bytes."""
    # bool is a subclass of int, and `true` is never a meaningful size.
    if isinstance(value, bool):
        raise ValueError(f"invalid size: {_SIZE_HELP}")
    if isinstance(value, int):
        if value < 0:
            raise ValueError("must not be negative")
        return value
    if not isinstance(value, str):
        raise ValueError(f"invalid size: {_SIZE_HELP}")
    match = _SIZE.match(value)
    if match is None:
        raise ValueError(f"invalid size: {_SIZE_HELP}")
    # Fractions of a byte are dropped: "1.5g" is 1610612736 bytes.
    return int(Decimal(match["amount"]) * _SIZE_UNITS[match["unit"].lower()])


def format_byte_size(value: int) -> str:
    """Render a size in the largest unit that represents it exactly."""
    for unit, factor in (("TB", 1024**4), ("GB", 1024**3), ("MB", 1024**2), ("KB", 1024)):
        if value and value % factor == 0:
            return f"{value // factor}{unit}"
    return str(value)


Duration = Annotated[
    timedelta,
    PlainValidator(parse_duration),
    PlainSerializer(format_duration, return_type=str),
    WithJsonSchema({"type": "string", "pattern": DURATION_PATTERN, "examples": ["30m", "26h"]}),
]

ByteSize = Annotated[
    int,
    PlainValidator(parse_byte_size),
    PlainSerializer(format_byte_size, return_type=str),
    WithJsonSchema(
        {
            "anyOf": [
                {"type": "integer", "minimum": 0},
                {"type": "string", "pattern": SIZE_PATTERN},
            ],
            "examples": ["10MB", "1g"],
        }
    ),
]
