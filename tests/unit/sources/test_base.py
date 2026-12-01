import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from restorecheck.errors import SourceError
from restorecheck.sources.base import (
    BackupRef,
    NoBackupFound,
    glob_match,
    open_destination,
    pick_newest,
)

T0 = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)


def _ref(name: str, modified_at: datetime = T0) -> BackupRef:
    return BackupRef(name=name, size=1, modified_at=modified_at, location=f"/b/{name}")


@pytest.mark.parametrize(
    ("relative", "pattern", "expected"),
    [
        ("shop-2026-12-01.dump", "shop-*.dump", True),
        ("shop-2026-12-01.dump.tmp", "shop-*.dump", False),
        ("old/shop-1.dump", "shop-*.dump", False),
        ("old/shop-1.dump", "*.dump", False),
        ("old/shop-1.dump", "*/*.dump", True),
        ("old/shop-1.dump", "old/*.dump", True),
        ("a.sql.gz", "?.sql.gz", True),
        ("ab.sql.gz", "?.sql.gz", False),
        ("db-1.dump", "db-[0-9].dump", True),
        ("Shop-1.dump", "shop-*.dump", False),
        ("anything", "*", True),
        ("", "*", True),
    ],
)
def test_glob_match(relative: str, pattern: str, expected: bool) -> None:
    assert glob_match(relative, pattern) is expected


def test_pick_newest_of_nothing() -> None:
    assert pick_newest([]) is None


def test_pick_newest_by_time() -> None:
    old, new = _ref("z-old.dump", T0), _ref("a-new.dump", T0 + timedelta(seconds=1))
    assert pick_newest([new, old]) is new
    assert pick_newest([old, new]) is new


def test_pick_newest_breaks_ties_by_name() -> None:
    first, second = _ref("shop-2026-12-01.dump"), _ref("shop-2026-12-02.dump")
    assert pick_newest([second, first]) is second
    assert pick_newest([first, second]) is second


def test_no_backup_found_message() -> None:
    assert NoBackupFound("/b matching *.dump").message == "no backup found in /b matching *.dump"


def test_open_destination_creates_a_private_file(tmp_path: Path) -> None:
    with open_destination(tmp_path, "x.dump") as writer:
        writer.write(b"data")
    assert (tmp_path / "x.dump").read_bytes() == b"data"
    if os.name == "posix":
        assert stat.S_IMODE((tmp_path / "x.dump").stat().st_mode) == 0o600


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "a\\b"])
def test_open_destination_refuses_paths(tmp_path: Path, name: str) -> None:
    with pytest.raises(SourceError, match="not a plain file name"):
        open_destination(tmp_path, name)


def test_open_destination_never_overwrites(tmp_path: Path) -> None:
    (tmp_path / "x.dump").write_bytes(b"keep")
    with pytest.raises(SourceError, match="already exists"):
        open_destination(tmp_path, "x.dump")
    assert (tmp_path / "x.dump").read_bytes() == b"keep"


def test_open_destination_reports_a_missing_directory(tmp_path: Path) -> None:
    with pytest.raises(SourceError, match="cannot create"):
        open_destination(tmp_path / "missing", "x.dump")
