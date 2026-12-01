"""Problems found in a configuration file and how they are shown.

Every problem carries the location of the offending key, rendered like
``targets[1].source.bucket``, and a short message. Messages describe what is wrong; they never
contain configuration values.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

Location = tuple[str | int, ...]

_BARE_KEY: Final = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")


@dataclass(frozen=True)
class Problem:
    """One thing wrong with the configuration."""

    location: Location
    message: str


def format_location(location: Location) -> str:
    """Render a location as ``a.b[1].c``; keys that are not plain words are quoted."""
    rendered = ""
    for part in location:
        if isinstance(part, int):
            rendered += f"[{part}]"
        elif _BARE_KEY.match(part):
            rendered += f".{part}" if rendered else part
        else:
            rendered += f"[{json.dumps(part)}]"
    return rendered or "(top level)"


def render_problems(source: str, problems: Sequence[Problem]) -> str:
    """Render all problems of one file as a message for a person."""
    lines = [f"invalid configuration {source}:"]
    lines.extend(f"  {format_location(p.location)}: {p.message}" for p in problems)
    return "\n".join(lines)
