import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from restorecheck.config import LocalSource
from restorecheck.errors import SourceError
from restorecheck.sources.base import BackupRef, NoBackupFound
from restorecheck.sources.local import LocalBackupSource

T0 = 1_764_561_600  # 2025-12-01T04:00:00Z


def _source(
    directory: Path, pattern: str = "*.dump", *, in_place: bool = False
) -> LocalBackupSource:
    config = LocalSource.model_validate(
        {"type": "local", "path": str(directory), "pattern": pattern, "in_place": in_place}
    )
    return LocalBackupSource(config)


def _backup(directory: Path, name: str, mtime: int, content: bytes = b"PGDMP") -> Path:
    path = directory / name
    path.write_bytes(content)
    os.utime(path, (mtime, mtime))
    return path


def _latest(source: LocalBackupSource) -> BackupRef:
    ref = source.latest()
    assert isinstance(ref, BackupRef)
    return ref


@pytest.fixture
def backups(tmp_path: Path) -> Path:
    directory = tmp_path / "backups"
    directory.mkdir()
    return directory


def test_newest_matching_file_wins(backups: Path) -> None:
    _backup(backups, "shop-1.dump", T0)
    newest = _backup(backups, "shop-2.dump", T0 + 60, b"PGDMP-newer")
    _backup(backups, "shop-3.dump.tmp", T0 + 120)
    _backup(backups, "notes.txt", T0 + 180)

    ref = _latest(_source(backups))

    assert ref == BackupRef(
        name="shop-2.dump",
        size=len(b"PGDMP-newer"),
        modified_at=datetime.fromtimestamp(T0 + 60, tz=UTC),
        location=str(newest),
    )
    assert ref.modified_at.tzinfo is UTC


def test_ties_are_broken_by_name(backups: Path) -> None:
    _backup(backups, "shop-2026-12-02.dump", T0)
    _backup(backups, "shop-2026-12-01.dump", T0)
    assert _latest(_source(backups)).name == "shop-2026-12-02.dump"


def test_directories_are_ignored(backups: Path) -> None:
    _backup(backups, "real.dump", T0)
    (backups / "newer.dump").mkdir()
    assert _latest(_source(backups)).name == "real.dump"


def test_pattern_is_case_sensitive(backups: Path) -> None:
    _backup(backups, "SHOP.DUMP", T0)
    assert isinstance(_source(backups).latest(), NoBackupFound)


def test_no_match_is_a_result_not_an_error(backups: Path) -> None:
    _backup(backups, "notes.txt", T0)
    result = _source(backups).latest()
    assert result == NoBackupFound(f"{backups} matching *.dump")


def test_missing_directory_is_a_source_error(tmp_path: Path) -> None:
    with pytest.raises(SourceError, match="backup directory does not exist"):
        _source(tmp_path / "missing").latest()


def test_file_instead_of_directory_is_a_source_error(tmp_path: Path) -> None:
    file = tmp_path / "file"
    file.write_text("x")
    with pytest.raises(SourceError, match="not a directory"):
        _source(file).latest()


def test_unreadable_directory_is_a_source_error(
    backups: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def deny(path: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("restorecheck.sources.local.os.scandir", deny)
    with pytest.raises(SourceError, match=r"cannot read backup directory .*: Permission denied"):
        _source(backups).latest()


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("creating symlinks is not permitted here")


def test_symlink_inside_the_directory_is_followed(backups: Path) -> None:
    target = _backup(backups, "real.data", T0)
    _symlink_or_skip(backups / "latest.dump", target)
    ref = _latest(_source(backups))
    assert ref.name == "latest.dump"
    assert ref.size == target.stat().st_size


def test_symlink_pointing_outside_is_ignored(backups: Path, tmp_path: Path) -> None:
    outside = _backup(tmp_path, "secret.dump", T0 + 60)
    _backup(backups, "real.dump", T0)
    _symlink_or_skip(backups / "evil.dump", outside)
    assert _latest(_source(backups)).name == "real.dump"


def test_broken_symlink_is_ignored(backups: Path) -> None:
    _symlink_or_skip(backups / "gone.dump", backups / "nothing-here")
    assert isinstance(_source(backups).latest(), NoBackupFound)


# fetch -------------------------------------------------------------------------------------------


@pytest.fixture
def dest(tmp_path: Path) -> Path:
    directory = tmp_path / "run"
    directory.mkdir()
    return directory


def test_fetch_copies_without_touching_the_source(backups: Path, dest: Path) -> None:
    content = os.urandom(3 * 1024 * 1024 + 17)  # more than one chunk
    original = _backup(backups, "shop.dump", T0, content)
    source = _source(backups)

    copy = source.fetch(_latest(source), dest)

    assert copy == dest / "shop.dump"
    assert copy.read_bytes() == content
    assert original.read_bytes() == content
    assert original.stat().st_mtime == T0


def test_fetch_in_place_returns_the_original_path(backups: Path, dest: Path) -> None:
    original = _backup(backups, "shop.dump", T0)
    source = _source(backups, in_place=True)
    assert source.fetch(_latest(source), dest) == original
    assert list(dest.iterdir()) == []


Change = Callable[[Path], None]


def _grow(path: Path) -> None:
    with path.open("ab") as file:
        file.write(b"more data")


def _touch(path: Path) -> None:
    os.utime(path, (T0 + 5, T0 + 5))


@pytest.mark.parametrize("change", [_grow, _touch])
@pytest.mark.parametrize("in_place", [False, True])
def test_fetch_detects_a_backup_that_changed_after_listing(
    backups: Path, dest: Path, change: Change, *, in_place: bool
) -> None:
    path = _backup(backups, "shop.dump", T0)
    source = _source(backups, in_place=in_place)
    ref = _latest(source)
    change(path)
    with pytest.raises(SourceError, match="changed while it was being read"):
        source.fetch(ref, dest)
    assert list(dest.iterdir()) == []


@pytest.mark.parametrize("in_place", [False, True])
def test_fetch_of_a_deleted_backup_is_a_source_error(
    backups: Path, dest: Path, *, in_place: bool
) -> None:
    path = _backup(backups, "shop.dump", T0)
    source = _source(backups, in_place=in_place)
    ref = _latest(source)
    path.unlink()
    with pytest.raises(SourceError, match=r"shop\.dump"):
        source.fetch(ref, dest)
    assert list(dest.iterdir()) == []


def test_fetch_never_overwrites_an_existing_file(backups: Path, dest: Path) -> None:
    _backup(backups, "shop.dump", T0)
    (dest / "shop.dump").write_bytes(b"keep")
    source = _source(backups)
    with pytest.raises(SourceError, match="already exists"):
        source.fetch(_latest(source), dest)
    assert (dest / "shop.dump").read_bytes() == b"keep"
