"""Backup sources (SPEC §5).

A source finds the latest backup that matches a pattern and downloads it into a private temporary
directory. Sources are strictly read-only: they never write, move or delete anything at the source.
Every source implements the same protocol and is built by `open_source`, so adding one does not
touch other modules.
"""

from restorecheck.sources.base import BackupRef, BackupSource, NoBackupFound
from restorecheck.sources.factory import open_source

__all__ = ["BackupRef", "BackupSource", "NoBackupFound", "open_source"]
