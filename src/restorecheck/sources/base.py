"""What every backup source shares: the backup reference, the protocol and selection helpers."""

import os
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from fnmatch import fnmatchcase
from pathlib import Path
from typing import BinaryIO, Final, Protocol

from restorecheck.errors import SourceError

# Large enough for few system calls, small enough to keep memory flat for multi-GB dumps.
CHUNK_SIZE: Final = 1024 * 1024
# Windows opens files in text mode unless told otherwise; elsewhere the flag does not exist.
_O_BINARY: Final[int] = getattr(os, "O_BINARY", 0)


@dataclass(frozen=True)
class BackupRef:
    """The newest backup of a source, as listed (before it is fetched)."""

    name: str
    """File name of the backup, without any directory or prefix."""
    size: int
    """Size in bytes at listing time."""
    modified_at: datetime
    """Last modification time, timezone-aware (UTC)."""
    location: str
    """Absolute path for local backups, ``s3://bucket/key`` for S3."""


@dataclass(frozen=True)
class NoBackupFound:
    """The source was readable but holds no backup matching the pattern.

    This is a result, not an error: "there is no backup" is the worst backup state and fails the
    ``backup_found`` check (exit 1), unlike an unreachable source (exit 3).
    """

    searched: str
    """Where the source looked, e.g. ``s3://backups/shop/ matching shop-*.dump``."""

    @property
    def message(self) -> str:
        return f"no backup found in {self.searched}"


class BackupSource(Protocol):
    """A read-only place where backups are found."""

    def describe(self) -> str:
        """Where this source looks, for logs and reports; never contains credentials."""
        ...

    def latest(self) -> BackupRef | NoBackupFound:
        """The newest matching backup. Raises `SourceError` when the source cannot be read."""
        ...

    def fetch(self, ref: BackupRef, dest_dir: Path) -> Path:
        """Make the backup available as a local file inside ``dest_dir`` and return its path.

        Raises `SourceError` when the backup cannot be read or changed since it was listed.
        """
        ...


def glob_match(relative: str, pattern: str) -> bool:
    """Shell-style match where ``*``, ``?`` and ``[...]`` never cross a ``/``.

    ``fnmatch`` alone lets ``*.dump`` match ``old/x.dump``; matching segment by segment keeps a
    pattern from reaching into sub-folders it does not name. Matching is case-sensitive everywhere.
    """
    parts = relative.split("/")
    pattern_parts = pattern.split("/")
    return len(parts) == len(pattern_parts) and all(
        fnmatchcase(part, pattern_part)
        for part, pattern_part in zip(parts, pattern_parts, strict=True)
    )


def pick_newest(candidates: Iterable[BackupRef]) -> BackupRef | None:
    """The most recently modified backup; on equal times the greatest name wins.

    Backup names usually carry a timestamp, so the name is the best tie-breaker when the source
    reports times with coarse precision (S3: whole seconds).
    """
    return max(candidates, key=lambda ref: (ref.modified_at, ref.name), default=None)


def open_destination(dest_dir: Path, name: str) -> BinaryIO:
    """Create ``dest_dir/name`` for writing, readable only by the owner, failing if it exists."""
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise SourceError("backup name is not a plain file name")
    path = dest_dir / name
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_BINARY, 0o600)
    except FileExistsError:
        raise SourceError(f"destination file already exists: {path}") from None
    except OSError as exc:
        raise SourceError(f"cannot create {path}: {exc.strerror}") from exc
    return os.fdopen(descriptor, "wb")
