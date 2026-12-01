"""Restore engines (SPEC §6).

An engine restores a backup file into a PostgreSQL database that exists only for this run and
always cleans up afterwards. The ``docker`` engine starts a labelled throwaway container with
resource limits and no published ports. The ``external`` engine restores into a database the user
provides and refuses to touch one that is not empty.
"""

from restorecheck.restore.base import RestoredDatabase, RestoreEngine
from restorecheck.restore.docker_engine import DockerEngine

__all__ = ["DockerEngine", "RestoreEngine", "RestoredDatabase"]
