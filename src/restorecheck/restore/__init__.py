"""Restore engines (SPEC §6).

An engine restores a backup file into a PostgreSQL database that exists only for this run and
always cleans up afterwards. The ``docker`` engine starts a labelled throwaway container with
resource limits and no published ports. The ``external`` engine restores into a database the user
provides and refuses to touch one that is not empty.
"""

from typing import assert_never

from restorecheck.config import DockerRestore, ExternalRestore
from restorecheck.restore.base import RestoredDatabase, RestoreEngine
from restorecheck.restore.docker_engine import DockerEngine
from restorecheck.restore.external_engine import ExternalEngine


def open_engine(config: DockerRestore | ExternalRestore) -> RestoreEngine:
    """The engine described by ``config``, so callers never import a concrete engine."""
    match config:
        case DockerRestore():
            return DockerEngine(config)
        case ExternalRestore():
            return ExternalEngine(config)
        case _:
            assert_never(config)


__all__ = ["DockerEngine", "ExternalEngine", "RestoreEngine", "RestoredDatabase", "open_engine"]
