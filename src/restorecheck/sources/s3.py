"""Backups in an S3-compatible bucket (SPEC §5).

Read-only by construction: the only API calls are ``ListObjectsV2`` and ``GetObject``. Error
messages are built from the bucket, prefix, S3 error code and HTTP status only, so they never carry
credentials or an endpoint URL.
"""

from datetime import UTC
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Final

import boto3
import structlog
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
from pydantic import SecretStr

from restorecheck import __version__
from restorecheck.config import S3Source
from restorecheck.errors import SourceError
from restorecheck.sources.base import (
    CHUNK_SIZE,
    BackupRef,
    NoBackupFound,
    glob_match,
    open_destination,
    pick_newest,
)

if TYPE_CHECKING:
    # The stubs are a development dependency; at run time the client is a plain botocore client.
    from mypy_boto3_s3 import S3Client

_log = structlog.get_logger(__name__)

CONNECT_TIMEOUT: Final = 10
READ_TIMEOUT: Final = 60
MAX_ATTEMPTS: Final = 5
_ACCESS_DENIED: Final = frozenset(
    {
        "AccessDenied",
        "AllAccessDisabled",
        "ExpiredToken",
        "InvalidAccessKeyId",
        "InvalidToken",
        "SignatureDoesNotMatch",
    }
)
_HTTP_FORBIDDEN: Final = 403
_HTTP_PRECONDITION_FAILED: Final = 412


def make_s3_client(config: S3Source) -> "S3Client":
    """An S3 client with timeouts and retries; credentials from the config or the AWS chain.

    Raises `SourceError` when the client cannot be set up, e.g. a broken AWS profile.
    """
    try:
        # A session of its own: boto3's module-level default session is global state.
        session = boto3.session.Session()
        return session.client(
            "s3",
            endpoint_url=config.endpoint_url,
            region_name=config.region,
            aws_access_key_id=_reveal(config.access_key_id),
            aws_secret_access_key=_reveal(config.secret_access_key),
            aws_session_token=_reveal(config.session_token),
            config=Config(
                connect_timeout=CONNECT_TIMEOUT,
                read_timeout=READ_TIMEOUT,
                # Total attempts, the first one included.
                retries={"mode": "standard", "total_max_attempts": MAX_ATTEMPTS},
                # Self-hosted S3 (MinIO, Hetzner, Wasabi, ...) rarely has DNS for bucket
                # subdomains, so paths are used whenever an endpoint is configured.
                s3={"addressing_style": "path" if config.endpoint_url else "auto"},
                user_agent_extra=f"restorecheck/{__version__}",
            ),
        )
    except BotoCoreError as exc:
        # The class name is enough to act on; the message may quote profile contents.
        raise SourceError(f"cannot set up the S3 client ({type(exc).__name__})") from exc


def _reveal(secret: SecretStr | None) -> str | None:
    return secret.get_secret_value() if secret is not None else None


class S3BackupSource:
    """The newest object under a prefix whose key, relative to the prefix, matches the pattern."""

    def __init__(self, config: S3Source, client: "S3Client") -> None:
        self._config = config
        self._client = client

    def describe(self) -> str:
        return f"{self._uri(self._config.prefix)} matching {self._config.pattern}"

    def latest(self) -> BackupRef | NoBackupFound:
        bucket, prefix = self._config.bucket, self._config.prefix
        candidates: list[BackupRef] = []
        listed = 0
        try:
            for page in self._client.get_paginator("list_objects_v2").paginate(
                Bucket=bucket, Prefix=prefix
            ):
                for item in page.get("Contents", []):
                    listed += 1
                    key = item["Key"]
                    relative = key[len(prefix) :]
                    # Keys ending in "/" are folder placeholders created by some consoles.
                    if relative.endswith("/") or not glob_match(relative, self._config.pattern):
                        continue
                    candidates.append(
                        BackupRef(
                            name=PurePosixPath(key).name,
                            size=item["Size"],
                            modified_at=item["LastModified"].astimezone(UTC),
                            location=self._uri(key),
                        )
                    )
        except ClientError as exc:
            raise self._client_error(exc) from exc
        except BotoCoreError as exc:
            raise _connection_error(exc) from exc
        newest = pick_newest(candidates)
        _log.debug(
            "listed S3 backups",
            location=self._uri(prefix),
            listed=listed,
            matching=len(candidates),
            selected=newest.name if newest else None,
        )
        return newest if newest is not None else NoBackupFound(self.describe())

    def fetch(self, ref: BackupRef, dest_dir: Path) -> Path:
        key = self._key(ref)
        # Created before the download starts, so the cleanup below only ever removes this file.
        writer = open_destination(dest_dir, ref.name)
        destination = dest_dir / ref.name
        try:
            with writer:
                # The precondition makes S3 refuse an object that was replaced after listing.
                response = self._client.get_object(
                    Bucket=self._config.bucket, Key=key, IfUnmodifiedSince=ref.modified_at
                )
                body = response["Body"]
                written = 0
                try:
                    for chunk in body.iter_chunks(CHUNK_SIZE):
                        writer.write(chunk)
                        written += len(chunk)
                finally:
                    body.close()
        except ClientError as exc:
            destination.unlink(missing_ok=True)
            if _status(exc) == _HTTP_PRECONDITION_FAILED:
                raise SourceError(
                    f"backup {ref.name} changed between listing and download"
                ) from exc
            raise self._client_error(exc) from exc
        except BotoCoreError as exc:
            destination.unlink(missing_ok=True)
            raise _connection_error(exc) from exc
        except OSError as exc:
            destination.unlink(missing_ok=True)
            raise SourceError(f"cannot write {destination}: {exc.strerror}") from exc
        if written != ref.size:
            destination.unlink(missing_ok=True)
            raise SourceError(
                f"downloaded {written} bytes of {ref.name}, but {ref.size} were listed"
            )
        return destination

    def _uri(self, key: str) -> str:
        return f"s3://{self._config.bucket}/{key}"

    def _key(self, ref: BackupRef) -> str:
        base = self._uri("")
        if not ref.location.startswith(base):
            msg = f"backup reference {ref.name} does not belong to {base}"
            raise ValueError(msg)
        return ref.location[len(base) :]

    def _client_error(self, exc: ClientError) -> SourceError:
        code = str(exc.response.get("Error", {}).get("Code", "Unknown"))
        status = _status(exc)
        where = self._uri(self._config.prefix)
        if code == "NoSuchBucket":
            return SourceError(f"bucket {self._config.bucket} does not exist")
        if code in _ACCESS_DENIED or status == _HTTP_FORBIDDEN:
            return SourceError(f"access denied to {where} ({code}, HTTP {status})")
        return SourceError(f"S3 request for {where} failed ({code}, HTTP {status})")


def _status(exc: ClientError) -> int | None:
    return exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")


def _connection_error(exc: BotoCoreError) -> SourceError:
    if isinstance(exc, NoCredentialsError):
        return SourceError(
            "no S3 credentials found: set them in the source or in the standard AWS environment"
        )
    # The class name says what failed (connect, read, DNS, ...); botocore's message can contain
    # the endpoint URL, which is left out.
    return SourceError(f"cannot reach the S3 endpoint ({type(exc).__name__})")
