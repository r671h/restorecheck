"""Backups in a local directory (SPEC §5).

Read-only: the directory is listed and files are opened for reading, nothing else. Symlinks are
followed only while they stay inside the configured directory, so a link cannot make the tool read
arbitrary files.
"""

import os
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import Path

import structlog

from restorecheck.config import LocalSource
from restorecheck.errors import SourceError
from restorecheck.sources.base import (
    CHUNK_SIZE,
    BackupRef,
    NoBackupFound,
    open_destination,
    pick_newest,
)

_log = structlog.get_logger(__name__)


class LocalBackupSource:
    """The newest file in a directory whose name matches the pattern."""

    def __init__(self, config: LocalSource) -> None:
        self._config = config
        self._directory = Path(config.path)

    def describe(self) -> str:
        return f"{self._directory} matching {self._config.pattern}"

    def latest(self) -> BackupRef | NoBackupFound:
        try:
            root = self._directory.resolve(strict=True)
            with os.scandir(root) as scan:
                entries = list(scan)
        except FileNotFoundError:
            raise SourceError(f"backup directory does not exist: {self._directory}") from None
        except NotADirectoryError:
            raise SourceError(f"backup path is not a directory: {self._directory}") from None
        except OSError as exc:
            raise SourceError(
                f"cannot read backup directory {self._directory}: {exc.strerror}"
            ) from exc

        candidates = [ref for entry in entries if (ref := self._candidate(entry, root)) is not None]
        newest = pick_newest(candidates)
        _log.debug(
            "listed local backups",
            directory=str(self._directory),
            matching=len(candidates),
            selected=newest.name if newest else None,
        )
        return newest if newest is not None else NoBackupFound(self.describe())

    def _candidate(self, entry: os.DirEntry[str], root: Path) -> BackupRef | None:
        if not fnmatchcase(entry.name, self._config.pattern):
            return None
        path = Path(entry.path)
        try:
            if entry.is_symlink():
                target = path.resolve(strict=True)
                if not target.is_relative_to(root):
                    _log.warning(
                        "ignoring symlink that points outside the backup directory",
                        name=entry.name,
                    )
                    return None
            if not entry.is_file():
                return None
            stat = entry.stat()
        except (OSError, RuntimeError) as exc:
            # A broken or looping link, or a file removed while listing: not a usable backup.
            _log.warning("ignoring unreadable directory entry", name=entry.name, error=str(exc))
            return None
        return BackupRef(
            name=entry.name,
            size=stat.st_size,
            modified_at=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
            location=str(path.absolute()),
        )

    def fetch(self, ref: BackupRef, dest_dir: Path) -> Path:
        source = Path(ref.location)
        if self._config.in_place:
            # Later steps only read the file, so it can be used where it is.
            self._check_unchanged(ref, source)
            return source
        # Created before the copy starts, so the cleanup below only ever removes this file.
        writer = open_destination(dest_dir, ref.name)
        destination = dest_dir / ref.name
        try:
            with writer, source.open("rb") as reader:
                while chunk := reader.read(CHUNK_SIZE):
                    writer.write(chunk)
            self._check_unchanged(ref, source)
        except OSError as exc:
            destination.unlink(missing_ok=True)
            raise SourceError(f"cannot copy backup {ref.name}: {exc.strerror}") from exc
        except SourceError:
            destination.unlink(missing_ok=True)
            raise
        return destination

    @staticmethod
    def _check_unchanged(ref: BackupRef, path: Path) -> None:
        try:
            stat = path.stat()
        except OSError as exc:
            raise SourceError(f"backup {ref.name} is no longer readable: {exc.strerror}") from exc
        modified_at = datetime.fromtimestamp(stat.st_mtime, tz=UTC)
        if stat.st_size != ref.size or modified_at != ref.modified_at:
            # Typically a dump that is still being written; a later run will see the final file.
            raise SourceError(f"backup {ref.name} changed while it was being read")
