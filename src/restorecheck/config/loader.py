"""Loading a configuration file: read, parse, interpolate, merge defaults, validate.

All problems of a file are reported together as one `ConfigError`, each with the path of the
offending key. Pydantic's own error text is never shown: it includes the input values, and an input
value may be a secret taken from the environment.
"""

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final, cast

from pydantic import ValidationError
from pydantic_core import ErrorDetails

from restorecheck.config.interpolation import interpolate
from restorecheck.config.models import PATTERN_MESSAGES, RestorecheckConfig
from restorecheck.config.problems import Location, Problem, render_problems
from restorecheck.config.yaml_loader import parse_yaml
from restorecheck.errors import ConfigError

_KEY_STEP: Final = "[key]"

# Blocks whose kind is chosen by a discriminator key, and the kind implied when the key is absent.
# When defaults and a target name different kinds, the target's block replaces the default one.
_KIND_KEYS: Final[Mapping[str, tuple[str, str | None]]] = {
    "source": ("type", None),
    "restore": ("engine", "docker"),
}
_FIXED_MESSAGES: Final = {"missing": "required", "extra_forbidden": "unknown key"}
_COMPARISONS: Final = {
    "greater_than": (">", "gt"),
    "greater_than_equal": (">=", "ge"),
    "less_than": ("<", "lt"),
    "less_than_equal": ("<=", "le"),
}


def load_config(path: Path, environ: Mapping[str, str]) -> RestorecheckConfig:
    """Load and validate the configuration file at ``path``.

    ``environ`` supplies the values for ``${VAR}`` references. Raises `ConfigError` with every
    problem found.
    """
    source = str(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"configuration file not found: {source}") from None
    except UnicodeDecodeError:
        raise ConfigError(f"{source}: not a UTF-8 text file") from None
    except OSError as exc:
        raise ConfigError(f"cannot read configuration file {source}: {exc.strerror}") from None

    document = parse_yaml(text, source)
    if document is None:
        raise ConfigError(f"{source}: the file is empty")
    if not isinstance(document, dict):
        raise ConfigError(f"{source}: expected a mapping of keys at the top level")

    interpolated, problems = interpolate(document, environ)
    if problems:
        raise ConfigError(render_problems(source, problems))
    # Interpolation keeps the shape of the document, so a mapping stays a mapping.
    data = cast("dict[object, object]", interpolated)

    merged = merge_defaults(data)
    try:
        return RestorecheckConfig.model_validate(merged)
    except ValidationError as exc:
        problems = translate_errors(
            exc.errors(include_input=False, include_url=False), data, merged
        )
        # Chaining would print the ValidationError, which contains the input values.
        raise ConfigError(render_problems(source, problems)) from None


def merge_defaults(data: Mapping[object, object]) -> dict[object, object]:
    """Merge ``defaults`` into every target: dicts merge recursively, the target wins, lists are
    replaced."""
    defaults = data.get("defaults")
    targets = data.get("targets")
    if not isinstance(defaults, dict) or not isinstance(targets, list):
        return dict(data)
    # A name in defaults would name every target without one; it is reported as an unknown key.
    base = {key: value for key, value in defaults.items() if key != "name"}
    merged_targets = [
        _merge(base, target) if isinstance(target, dict) else target for target in targets
    ]
    return {**data, "targets": merged_targets}


def _merge(
    base: Mapping[object, object], override: Mapping[object, object]
) -> dict[object, object]:
    result = dict(base)
    for key, value in override.items():
        current = result.get(key)
        if (
            isinstance(current, dict)
            and isinstance(value, dict)
            and _same_kind(key, current, value)
        ):
            result[key] = _deep_merge(current, value)
        else:
            result[key] = value
    return result


def _deep_merge(
    base: Mapping[object, object], override: Mapping[object, object]
) -> dict[object, object]:
    result = dict(base)
    for key, value in override.items():
        current = result.get(key)
        result[key] = (
            _deep_merge(current, value)
            if isinstance(current, dict) and isinstance(value, dict)
            else value
        )
    return result


def _same_kind(
    key: object, base: Mapping[object, object], override: Mapping[object, object]
) -> bool:
    if not isinstance(key, str) or key not in _KIND_KEYS:
        return True
    field, implied = _KIND_KEYS[key]
    if field not in override:
        return True
    current = base.get(field, implied)
    return current is None or current == override[field]


def translate_errors(
    errors: Sequence[ErrorDetails], data: Mapping[object, object], merged: Mapping[object, object]
) -> list[Problem]:
    """Turn pydantic errors into problems with file paths and value-free messages.

    ``data`` is the document before merging, ``merged`` the one that was validated: an error inside
    a target whose key comes only from ``defaults`` is reported once, at its place in ``defaults``.
    """
    problems: list[Problem] = []
    for error in errors:
        location = _without_union_tags(tuple(error["loc"]), merged)
        message = _message(error)
        # Pydantic marks an invalid mapping key (e.g. a table name) with a trailing "[key]" step.
        if location and location[-1] == _KEY_STEP:
            location, message = location[:-1], f"invalid name: {message}"
        problem = Problem(_attribute(location, data, merged), message)
        if problem not in problems:
            problems.append(problem)
    return problems


def _without_union_tags(location: Location, merged: Mapping[object, object]) -> Location:
    # Pydantic adds the tag of a discriminated union to the error path ("restore.docker.cpus").
    # A tag is recognisable as a step that is not a key of the data but its discriminator value.
    cleaned: list[str | int] = []
    node: object = merged
    for part in location:
        is_tag = (
            isinstance(node, dict)
            and isinstance(part, str)
            and part not in node
            and part in (node.get("type"), node.get("engine", "docker"))
        )
        if is_tag:
            continue
        cleaned.append(part)
        node = _child(node, part)
    return tuple(cleaned)


def _attribute(
    location: Location, data: Mapping[object, object], merged: Mapping[object, object]
) -> Location:
    match location:
        case ("targets", int() as index, *tail):
            rest: Location = tuple(tail)
        case _:
            return location
    if not rest or _has_path(_child(data.get("targets"), index), rest):
        return location
    # The value came from defaults only if the merged target holds it and defaults has it; a
    # missing key is absent from both and stays reported at the target.
    from_defaults = _has_path(_child(merged.get("targets"), index), rest) and _has_path(
        data.get("defaults"), rest
    )
    return ("defaults", *rest) if from_defaults else location


def _has_path(node: object, path: Location) -> bool:
    for part in path:
        if isinstance(node, dict) and part in node:
            node = node[part]
            continue
        if isinstance(node, list) and isinstance(part, int) and 0 <= part < len(node):
            node = node[part]
            continue
        return False
    return True


def _child(node: object, part: str | int) -> object:
    if isinstance(node, dict):
        return node.get(part)
    if isinstance(node, list) and isinstance(part, int) and 0 <= part < len(node):
        return node[part]
    return None


def _message(error: ErrorDetails) -> str:
    kind = error["type"]
    context = error.get("ctx") or {}
    if kind in _FIXED_MESSAGES:
        return _FIXED_MESSAGES[kind]
    if kind in _COMPARISONS:
        operator, key = _COMPARISONS[kind]
        return f"must be {operator} {_number(context[key])}"
    if kind == "literal_error":
        return f"must be {context['expected']}"
    if kind == "string_pattern_mismatch":
        return PATTERN_MESSAGES.get(str(context["pattern"]), error["msg"])
    if kind == "value_error":
        return str(context["error"])
    return error["msg"]


def _number(value: object) -> object:
    # Bounds of float fields arrive as floats: show "> 0", not "> 0.0".
    return int(value) if isinstance(value, float) and value.is_integer() else value
