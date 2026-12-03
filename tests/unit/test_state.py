import io
import json
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest

from restorecheck.checks.results import Status, TargetResult
from restorecheck.logging import LogFormat, LogLevel, configure_logging
from restorecheck.sources import BackupRef
from restorecheck.state import StateStore

T1 = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)
T2 = datetime(2026, 12, 2, 4, 0, tzinfo=UTC)


def _result(
    status: Status, size: int | None, at: datetime = T1, target: str = "shop"
) -> TargetResult:
    backup = BackupRef("shop.dump", size, at, "/b/shop.dump") if size is not None else None
    return TargetResult(target=target, status=status, started_at=at, finished_at=at, backup=backup)


def test_disabled_store_keeps_state_in_memory() -> None:
    store = StateStore.disabled()
    assert not store.enabled
    store.record(_result("passed", 100))
    assert store.last_success_size("shop") == 100


def test_record_and_reload(tmp_path: Path) -> None:
    path = tmp_path / "state" / "state.json"
    store = StateStore.load(path)
    assert store.enabled
    assert store.get("shop") is None
    store.record(_result("passed", 100, T1))
    store.record(_result("failed", 40, T2))

    reloaded = StateStore.load(path)
    state = reloaded.get("shop")
    assert state is not None
    assert state.last_status == "failed"
    assert state.last_run_at == T2
    assert state.last_backup is not None
    assert state.last_backup.size == 40
    # The size-drop check compares with the last *successful* run.
    assert reloaded.last_success_size("shop") == 100
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["state_version"] == 1


def test_error_without_backup_keeps_the_last_success(tmp_path: Path) -> None:
    store = StateStore.load(tmp_path / "state.json")
    store.record(_result("passed", 100))
    store.record(_result("error", None, T2))
    state = store.get("shop")
    assert state is not None
    assert (state.last_status, state.last_backup) == ("error", None)
    assert store.last_success_size("shop") == 100


@pytest.mark.parametrize("content", [b"{not json", b'{"state_version": 99}', b"[]", b"\xff\xfe"])
def test_corrupt_file_is_ignored_with_a_warning(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "state.json"
    path.write_bytes(content)
    stream = io.StringIO()
    configure_logging(LogLevel.WARNING, LogFormat.JSON, stream)
    store = StateStore.load(path)
    assert store.get("shop") is None
    assert json.loads(stream.getvalue())["event"] == "ignoring unreadable state file"
    store.record(_result("passed", 1))
    assert StateStore.load(path).last_success_size("shop") == 1


def test_unknown_keys_from_newer_versions_are_ignored(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    path.write_text(
        json.dumps(
            {
                "state_version": 1,
                "future": True,
                "targets": {
                    "shop": {"last_status": "passed", "last_run_at": T1.isoformat(), "extra": 1}
                },
            }
        ),
        encoding="utf-8",
    )
    state = StateStore.load(path).get("shop")
    assert state is not None
    assert state.last_status == "passed"


def test_failed_write_keeps_the_old_file_and_is_only_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "state.json"
    store = StateStore.load(path)
    store.record(_result("passed", 100))
    before = path.read_bytes()

    def fail(self: Path, target: Path) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "replace", fail)
    stream = io.StringIO()
    configure_logging(LogLevel.WARNING, LogFormat.JSON, stream)
    store.record(_result("failed", 1, T2))
    assert path.read_bytes() == before
    assert json.loads(stream.getvalue())["event"] == "could not write the state file"
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]


def test_concurrent_records_all_reach_the_file(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    store = StateStore.load(path)
    names = [f"t{number}" for number in range(16)]
    threads = [
        threading.Thread(target=store.record, args=(_result("passed", 1, target=name),))
        for name in names
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    reloaded = StateStore.load(path)
    assert all(reloaded.get(name) is not None for name in names)
    assert list(tmp_path.iterdir()) == [path]
