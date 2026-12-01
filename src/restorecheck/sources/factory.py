"""Building a source from its configuration, so callers never import a concrete source."""

from collections.abc import Callable
from typing import TYPE_CHECKING, assert_never

from restorecheck.config import LocalSource, S3Source
from restorecheck.sources.base import BackupSource
from restorecheck.sources.local import LocalBackupSource
from restorecheck.sources.s3 import S3BackupSource, make_s3_client

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client


def open_source(
    config: LocalSource | S3Source,
    *,
    s3_client_factory: "Callable[[S3Source], S3Client]" = make_s3_client,
) -> BackupSource:
    """The source described by ``config``. ``s3_client_factory`` exists for tests."""
    match config:
        case LocalSource():
            return LocalBackupSource(config)
        case S3Source():
            return S3BackupSource(config, s3_client_factory(config))
        case _:
            assert_never(config)
