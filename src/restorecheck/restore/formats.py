"""Recognising the format of a backup file by its first bytes (SPEC §6)."""

from pathlib import Path
from typing import Final

from restorecheck.config.models import BackupFormat
from restorecheck.errors import EngineError, RestoreError
from restorecheck.restore.base import ResolvedFormat

_CUSTOM_MAGIC: Final = b"PGDMP"
_GZIP_MAGIC: Final = b"\x1f\x8b"
# A tar archive (pg_dump -Ft) carries "ustar" at byte 257.
_TAR_MAGIC: Final = b"ustar"
_TAR_MAGIC_OFFSET: Final = 257
_HEADER_SIZE: Final = 512


def resolve_format(backup: Path, configured: BackupFormat) -> ResolvedFormat:
    """The format to restore ``backup`` with: the configured one, or detected for ``auto``.

    Raises `RestoreError` for an empty file or an unsupported format: such a backup cannot be
    restored, which is what the ``restore_succeeded`` check reports.
    """
    try:
        with backup.open("rb") as file:
            header = file.read(_HEADER_SIZE)
    except OSError as exc:
        raise EngineError(f"cannot read the backup file: {exc.strerror}") from exc
    if not header:
        raise RestoreError("the backup file is empty")
    if configured != "auto":
        return configured
    if header.startswith(_CUSTOM_MAGIC):
        return "custom"
    if header.startswith(_GZIP_MAGIC):
        return "plain-gzip"
    if header[_TAR_MAGIC_OFFSET : _TAR_MAGIC_OFFSET + len(_TAR_MAGIC)] == _TAR_MAGIC:
        raise RestoreError(
            "pg_dump tar format (-Ft) is not supported: use the custom format (-Fc) or plain SQL"
        )
    return "plain"
