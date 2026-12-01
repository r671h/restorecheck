"""Configuration loading and validation (SPEC §4).

Turns the YAML file into validated, immutable models: ``${VAR}`` and ``${VAR:-default}``
interpolation from the environment, duration and size parsing, merging of ``defaults`` into every
target, and rejection of unknown keys so that typos never pass silently. Errors name the bad key,
never a secret value.
"""

from restorecheck.config.loader import load_config
from restorecheck.config.models import (
    Api,
    Assertions,
    DockerRestore,
    ExternalRestore,
    LocalSource,
    Metrics,
    Notifications,
    RestorecheckConfig,
    S3Source,
    Serve,
    Target,
)
from restorecheck.config.schema import config_json_schema

__all__ = [
    "Api",
    "Assertions",
    "DockerRestore",
    "ExternalRestore",
    "LocalSource",
    "Metrics",
    "Notifications",
    "RestorecheckConfig",
    "S3Source",
    "Serve",
    "Target",
    "config_json_schema",
    "load_config",
]
