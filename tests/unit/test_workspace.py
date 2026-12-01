import io
import json
import os
import stat
from pathlib import Path

import pytest

from restorecheck.logging import LogFormat, LogLevel, configure_logging
from restorecheck.workspace import _retry_or_log, private_directory


def test_private_directory_is_private_and_removed() -> None:
    with private_directory() as path:
        assert path.is_dir()
        assert path.name.startswith("restorecheck-")
        if os.name == "posix":
            assert stat.S_IMODE(path.stat().st_mode) == 0o700
        (path / "backup.dump").write_bytes(b"data")
    assert not path.exists()


def _fail_inside(seen: list[Path]) -> None:
    with private_directory() as path:
        seen.append(path)
        (path / "backup.dump").write_bytes(b"data")
        raise RuntimeError("boom")


def test_private_directory_is_removed_after_an_error() -> None:
    seen: list[Path] = []
    with pytest.raises(RuntimeError, match="boom"):
        _fail_inside(seen)
    [path] = seen
    assert not path.exists()


def test_read_only_files_are_removed_too() -> None:
    with private_directory() as path:
        file = path / "backup.dump"
        file.write_bytes(b"data")
        file.chmod(stat.S_IREAD)
    assert not path.exists()


def test_cleanup_failure_is_logged_not_raised(tmp_path: Path) -> None:
    stream = io.StringIO()
    configure_logging(LogLevel.WARNING, LogFormat.JSON, stream)

    def still_failing(_name: str) -> None:
        raise PermissionError(13, "Permission denied")

    _retry_or_log(still_failing, str(tmp_path / "locked"), OSError(16, "Device or resource busy"))
    _retry_or_log(still_failing, str(tmp_path), PermissionError(13, "Permission denied"))

    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert [event["event"] for event in events] == ["could not remove temporary file"] * 2
