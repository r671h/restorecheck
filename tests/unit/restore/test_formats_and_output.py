import gzip
import io
import tarfile
from pathlib import Path

import pytest

from restorecheck.errors import EngineError, RestoreError
from restorecheck.restore.formats import resolve_format
from restorecheck.restore.output import MAX_MESSAGES, classify, summarise_log


def _file(tmp_path: Path, content: bytes) -> Path:
    path = tmp_path / "backup"
    path.write_bytes(content)
    return path


def _tar() -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo("toc.dat")
        info.size = 3
        archive.addfile(info, io.BytesIO(b"abc"))
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (b"PGDMP\x01\x0e\x00", "custom"),
        (gzip.compress(b"CREATE TABLE t ();"), "plain-gzip"),
        (b"--\n-- PostgreSQL database dump\n", "plain"),
        (b"CREATE TABLE t ();", "plain"),
    ],
)
def test_format_is_detected_by_magic_bytes(tmp_path: Path, content: bytes, expected: str) -> None:
    assert resolve_format(_file(tmp_path, content), "auto") == expected


def test_configured_format_wins(tmp_path: Path) -> None:
    assert resolve_format(_file(tmp_path, b"PGDMP"), "plain") == "plain"


def test_empty_backup_cannot_be_restored(tmp_path: Path) -> None:
    with pytest.raises(RestoreError, match="the backup file is empty"):
        resolve_format(_file(tmp_path, b""), "auto")
    with pytest.raises(RestoreError, match="the backup file is empty"):
        resolve_format(_file(tmp_path, b""), "custom")


def test_tar_format_is_refused(tmp_path: Path) -> None:
    with pytest.raises(RestoreError, match=r"tar format \(-Ft\) is not supported"):
        resolve_format(_file(tmp_path, _tar()), "auto")


def test_unreadable_backup_is_an_engine_error(tmp_path: Path) -> None:
    with pytest.raises(EngineError, match="cannot read the backup file"):
        resolve_format(tmp_path, "auto")


# Classification ----------------------------------------------------------------------------------

WARNINGS = [
    'pg_restore: error: could not execute query: ERROR:  role "shop_app" does not exist',
    'psql:/tmp/restorecheck/backup:42: ERROR:  role "shop_readonly" does not exist',
    'pg_restore: error: could not execute query: ERROR:  extension "postgis" is not available',
    "ERROR:  must be owner of extension plpgsql",
    'ERROR:  schema "public" already exists',
    "ERROR:  must be owner of schema public",
    'psql:<stdin>:23: ERROR:  unrecognized configuration parameter "transaction_timeout"',
]

ERRORS = [
    (
        'psql:/tmp/restorecheck/backup:7: ERROR:  syntax error at or near "CREAT"',
        'syntax error at or near "…"',
    ),
    (
        'ERROR:  invalid input syntax for type integer: "4111-1111-1111-1111"',
        'invalid input syntax for type integer: "…"',
    ),
    (
        "pg_restore: error: input file does not appear to be a valid archive",
        "input file does not appear to be a valid archive",
    ),
    (
        "pg_restore: error: could not read input file: end of file",
        "could not read input file: end of file",
    ),
    ("gzip: stdin: unexpected end of file", "stdin: unexpected end of file"),
    (
        "FATAL:  terminating connection due to administrator command",
        "terminating connection due to administrator command",
    ),
]


@pytest.mark.parametrize("line", WARNINGS)
def test_benign_problems_are_warnings(line: str) -> None:
    result = classify(line + "\n", exit_code=1)
    assert result.errors == ()
    assert len(result.warnings) == 1


@pytest.mark.parametrize(("line", "expected"), ERRORS)
def test_real_problems_are_errors(line: str, expected: str) -> None:
    result = classify(line + "\n", exit_code=1)
    assert result.errors == (expected,)
    assert result.summary() == expected


def test_context_lines_never_reach_the_summary() -> None:
    stderr = "\n".join(
        [
            "pg_restore: while PROCESSING TOC:",
            "pg_restore: from TOC entry 3401; 0 16390 TABLE DATA customers shop_app",
            'pg_restore: error: COPY failed for table "customers": ERROR:  duplicate key value '
            'violates unique constraint "customers_pkey"',
            "DETAIL:  Key (email)=(alice@example.com) already exists.",
            'CONTEXT:  COPY customers, line 1: "1\talice@example.com\tAlice Secret"',
            "Command was: COPY public.customers (id, email, name) FROM stdin;",
            "LINE 1: SELECT * FROM customers WHERE email = 'alice@example.com'",
            "                                                ^",
            "pg_restore: warning: errors ignored on restore: 1",
        ]
    )
    result = classify(stderr, exit_code=1)
    assert result.errors == ('duplicate key value violates unique constraint "…"',)
    assert "alice" not in repr(result)
    assert "Secret" not in repr(result)


def test_repeated_messages_are_counted() -> None:
    line = 'ERROR:  role "shop_app" does not exist\n'
    assert classify(line * 3, exit_code=1).warnings == ('role "shop_app" does not exist (3 times)',)


def test_many_distinct_errors_are_truncated() -> None:
    stderr = "".join(f"ERROR:  relation number {index} is broken\n" for index in range(15))
    errors = classify(stderr, exit_code=1).errors
    assert len(errors) == MAX_MESSAGES + 1
    assert errors[-1] == "and 5 more"


def test_long_messages_are_shortened() -> None:
    [message] = classify("ERROR:  " + "x" * 1000 + "\n", exit_code=1).errors
    assert len(message) == 300
    assert message.endswith("…")


def test_failure_without_a_message_reports_the_exit_status() -> None:
    assert classify("", exit_code=137).errors == ("the restore command exited with status 137",)


def test_clean_restore_has_no_problems() -> None:
    result = classify("psql:x:1: NOTICE:  table does not exist, skipping\n", exit_code=0)
    assert (result.errors, result.warnings) == ((), ())


def test_passwords_in_urls_are_redacted() -> None:
    line = "ERROR:  could not connect to server postgresql://app:hunter2@db/x\n"
    [message] = classify(line, exit_code=1).errors
    assert "hunter2" not in message


def test_log_summary_drops_statements() -> None:
    lines = [
        "FATAL:  data directory has wrong ownership",
        "STATEMENT:  INSERT INTO cards VALUES ('4111-1111')",
        'LOG:  could not open file "pg_hba.conf"',
    ]
    summary = summarise_log(lines)
    assert "4111" not in summary
    assert summary == 'FATAL:  data directory has wrong ownership | LOG:  could not open file "…"'
