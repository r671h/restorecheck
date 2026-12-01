"""Restore engines (SPEC §6).

An engine restores a backup file into a PostgreSQL database that exists only for this run and
always cleans up afterwards. The ``docker`` engine starts a labelled throwaway container with
resource limits and no published ports. The ``external`` engine restores into a database the user
provides and refuses to touch one that is not empty.
"""

from typing import assert_never

from restorecheck.config import DockerRestore, ExternalRestore
from restorecheck.errors import EngineError
from restorecheck.restore.base import RestoredDatabase, RestoreEngine
from restorecheck.restore.docker_engine import DockerEngine


def open_engine(config: DockerRestore | ExternalRestore) -> RestoreEngine:
    """The engine described by ``config``, so callers never import a concrete engine."""
    match config:
        case DockerRestore():
            return DockerEngine(config)
        case ExternalRestore():
            raise EngineError("the external restore engine is not available yet")
        case _:
            assert_never(config)


__all__ = ["DockerEngine", "RestoreEngine", "RestoredDatabase", "open_engine"]
