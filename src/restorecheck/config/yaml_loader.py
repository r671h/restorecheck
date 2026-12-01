"""YAML parsing for configuration files.

PyYAML implements YAML 1.1, where ``on``, ``off``, ``yes``, ``no`` (in any case) are booleans: the
configuration key ``on: failure`` would become ``{True: "failure"}`` and a value ``NO`` would
become ``False``. The loader here only treats ``true`` and ``false`` as booleans, as YAML 1.2 does,
and rejects duplicate keys, which PyYAML otherwise resolves silently in favour of the last one.
"""

import re
from collections.abc import Hashable
from typing import Any

import yaml
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode

from restorecheck.errors import ConfigError

_BOOL_TAG = "tag:yaml.org,2002:bool"
_MERGE_TAG = "tag:yaml.org,2002:merge"


class _ConfigLoader(yaml.SafeLoader):
    """SafeLoader with YAML 1.2 booleans and duplicate key detection."""

    # Any matches the signature of PyYAML's constructor, which builds arbitrary YAML values.
    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        seen: set[object] = set()
        for key_node, _value_node in node.value:
            if key_node.tag == _MERGE_TAG:
                continue
            key = self.construct_object(key_node, deep=deep)
            try:
                duplicate = key in seen
            except TypeError:  # unhashable keys are reported by the base class
                continue
            if duplicate:
                raise ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"found duplicate key {key!r}",
                    key_node.start_mark,
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


_ConfigLoader.yaml_implicit_resolvers = {
    first: [(tag, regexp) for tag, regexp in resolvers if tag != _BOOL_TAG]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_ConfigLoader.add_implicit_resolver(
    _BOOL_TAG, re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF")
)


def parse_yaml(text: str, source: str) -> object:
    """Parse one YAML document; errors name the line and column but quote no content."""
    try:
        # The loader is a SafeLoader subclass, so no arbitrary objects can be constructed.
        return yaml.load(text, Loader=_ConfigLoader)  # noqa: S506
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        where = f"{source}:{mark.line + 1}:{mark.column + 1}" if mark else source
        problem = exc.problem or "invalid YAML"
        context = f"{exc.context}: " if exc.context else ""
        raise ConfigError(f"{where}: {context}{problem}") from None
    except yaml.YAMLError:
        raise ConfigError(f"{source}: invalid YAML") from None
