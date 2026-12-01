"""The state file: what the last runs found, per target (SPEC §7).

It enables the size-drop check (against the last successful run) and change notifications. It is
optional and never decides a run: a missing or corrupt file is logged and treated as empty, and a
failed write is logged without changing the exit code. Writes are atomic (temporary file in the same
directory, fsync, rename), so a crash never leaves a half-written file.
"""

import json
import os
import secrets
from datetime import datetime
from pathlib import Path
from typing import Literal

import structlog
from pydantic import BaseModel, ConfigDict, ValidationError

from restorecheck.checks.results import Status, TargetResult

_log = structlog.get_logger(__name__)


class _Model(BaseModel):
    # Unknown keys are ignored so that a newer version's file can still be read.
    model_config = ConfigDict(extra="ignore", frozen=True)


class BackupSeen(_Model):
    name: str
    size: int


class Success(_Model):
    at: datetime
    backup_size: int


class TargetState(_Model):
    last_status: Status
    last_run_at: datetime
    last_backup: BackupSeen | None = None
    last_success: Success | None = None


class _StateFile(_Model):
    state_version: Literal[1] = 1
    targets: dict[str, TargetState] = {}


class StateStore:
    """Reads the state at start-up and rewrites it after every target."""

    def __init__(self, path: Path | None, targets: dict[str, TargetState] | None = None) -> None:
        self._path = path
        self._targets = dict(targets or {})

    @classmethod
    def disabled(cls) -> "StateStore":
        return cls(None)

    @classmethod
    def load(cls, path: Path) -> "StateStore":
        try:
            document = _StateFile.model_validate_json(path.read_bytes())
        except FileNotFoundError:
            return cls(path)
        except (OSError, ValidationError, ValueError) as exc:
            # The file only adds information; a run must not fail because it is damaged.
            _log.warning("ignoring unreadable state file", path=str(path), error=type(exc).__name__)
            return cls(path)
        return cls(path, document.targets)

    @property
    def enabled(self) -> bool:
        return self._path is not None

    def get(self, target: str) -> TargetState | None:
        return self._targets.get(target)

    def last_success_size(self, target: str) -> int | None:
        state = self._targets.get(target)
        return state.last_success.backup_size if state and state.last_success else None

    def record(self, result: TargetResult) -> None:
        previous = self._targets.get(result.target)
        backup = result.backup
        success = previous.last_success if previous else None
        if result.status == "passed" and backup is not None:
            success = Success(at=result.finished_at, backup_size=backup.size)
        self._targets[result.target] = TargetState(
            last_status=result.status,
            last_run_at=result.finished_at,
            last_backup=BackupSeen(name=backup.name, size=backup.size) if backup else None,
            last_success=success,
        )
        if self._path is not None:
            self._save(self._path)

    def _save(self, path: Path) -> None:
        document = _StateFile(targets=self._targets).model_dump(mode="json")
        temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with temporary.open("w", encoding="utf-8") as file:
                json.dump(document, file, indent=2, sort_keys=True)
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(path)
        except OSError as exc:
            temporary.unlink(missing_ok=True)
            _log.warning("could not write the state file", path=str(path), error=exc.strerror)
