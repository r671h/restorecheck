"""What every restore engine shares: the restored database and the engine protocol."""

from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import quote

from pydantic import SecretStr

from restorecheck.config.models import BackupFormat

ResolvedFormat = Literal["custom", "plain", "plain-gzip"]


@dataclass(frozen=True)
class RestoredDatabase:
    """A database restored from a backup, available while the engine's context is open."""

    host: str
    port: int
    database: str
    user: str
    password: SecretStr
    server_version: str
    format: ResolvedFormat
    duration: timedelta
    warnings: tuple[str, ...] = ()
    """Restore problems that do not make the backup bad, e.g. a role that does not exist."""
    conninfo: SecretStr | None = None
    """The complete connection string when the fields above cannot express it (SSL options)."""

    @property
    def dsn(self) -> SecretStr:
        """Connection string; secret because it carries the password."""
        if self.conninfo is not None:
            return self.conninfo
        password = quote(self.password.get_secret_value(), safe="")
        user, database = quote(self.user, safe=""), quote(self.database, safe="")
        return SecretStr(f"postgresql://{user}:{password}@{self.host}:{self.port}/{database}")


class RestoreEngine(Protocol):
    """Restores a backup file into a database that exists only for one run."""

    def restore(
        self,
        backup: Path,
        *,
        backup_format: BackupFormat,
        target: str,
        run_id: str,
        timeout: timedelta | None = None,
    ) -> AbstractContextManager[RestoredDatabase]:
        """Restore ``backup`` and yield the database; everything is removed when the context ends.

        ``timeout`` shortens the configured timeout, e.g. by the time the download took.

        Raises `RestoreError` when the backup itself cannot be restored (exit 1), `EngineError`
        when the restore environment fails and `RunTimeoutError` when the timeout expires (exit 3).
        """
        ...
