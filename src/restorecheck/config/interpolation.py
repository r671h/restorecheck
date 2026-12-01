"""Environment variable interpolation (SPEC §4).

Runs on the parsed YAML tree before validation, on string values only (never on keys):

- ``${VAR}`` is replaced by the value of ``VAR``;
- ``${VAR:-default}`` uses ``default`` when ``VAR`` is unset or empty, like the shell;
- ``$${...}`` is an escape for a literal ``${...}``.

Working on the tree rather than on the raw text means a value can never change the YAML structure.
Problems name the variable and where it was used, never a value.
"""

import re
from collections.abc import Mapping
from typing import Final

from restorecheck.config.problems import Location, Problem

# Alternatives in order: the escape, a complete reference, an unterminated reference.
_TOKEN: Final = re.compile(r"\$\$\{|\$\{(?P<body>[^}]*)\}|\$\{")
_REFERENCE_BODY: Final = re.compile(
    r"^(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?::-(?P<default>.*))?$", re.S
)
_SYNTAX_HELP: Final = (
    "invalid variable reference: use ${NAME} or ${NAME:-default}, or $${ for a literal ${"
)


def interpolate(
    data: object, environ: Mapping[str, str], location: Location = ()
) -> tuple[object, list[Problem]]:
    """Return ``data`` with every reference replaced, and the problems found on the way."""
    problems: list[Problem] = []
    result = _walk(data, environ, location, problems)
    return result, problems


def _walk(
    node: object, environ: Mapping[str, str], loc: Location, problems: list[Problem]
) -> object:
    if isinstance(node, dict):
        return {
            key: _walk(value, environ, (*loc, _key(key)), problems) for key, value in node.items()
        }
    if isinstance(node, list):
        return [_walk(item, environ, (*loc, index), problems) for index, item in enumerate(node)]
    if isinstance(node, str):
        return _substitute(node, environ, loc, problems)
    return node


def _key(key: object) -> str | int:
    return key if isinstance(key, str | int) and not isinstance(key, bool) else str(key)


def _substitute(
    text: str, environ: Mapping[str, str], loc: Location, problems: list[Problem]
) -> str:
    def replace(match: re.Match[str]) -> str:
        matched = match.group(0)
        if matched == "$${":
            return "${"
        body = match.group("body")
        if body is None:
            problems.append(Problem(loc, _SYNTAX_HELP))
            return matched
        reference = _REFERENCE_BODY.match(body)
        if reference is None:
            problems.append(Problem(loc, _SYNTAX_HELP))
            return matched
        name, default = reference.group("name"), reference.group("default")
        value = environ.get(name)
        if default is not None and not value:
            return default
        if value is None:
            problems.append(Problem(loc, f"environment variable {name} is not set"))
            return matched
        return value

    return _TOKEN.sub(replace, text)
