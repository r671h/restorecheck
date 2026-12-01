"""Short human-readable sizes and ages for reports and check results."""

from datetime import timedelta
from typing import Final

_SIZE_UNITS: Final = ("B", "KB", "MB", "GB", "TB")
_KIB: Final = 1024


def size(value: int) -> str:
    """``1536`` → ``1.5KB``; 1024-based like the configuration."""
    amount = float(value)
    for unit in _SIZE_UNITS:
        if abs(amount) < _KIB or unit == _SIZE_UNITS[-1]:
            return f"{amount:.0f}{unit}" if unit == "B" else f"{amount:.1f}{unit}"
        amount /= _KIB
    raise AssertionError("unreachable")  # pragma: no cover


def age(value: timedelta) -> str:
    """``timedelta(hours=26, minutes=5)`` → ``1d 2h``; two units at most, never negative."""
    seconds = max(int(value.total_seconds()), 0)
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, seconds = divmod(rest, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"
