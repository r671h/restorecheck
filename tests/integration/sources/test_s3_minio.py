"""S3 source against a real MinIO server in a container."""

import os
import socket
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING

import boto3
import pytest
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import HttpWaitStrategy

from restorecheck.config import S3Source
from restorecheck.errors import SourceError
from restorecheck.sources import BackupRef, BackupSource, NoBackupFound, open_source

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

pytestmark = pytest.mark.integration

# The official minio/minio image no longer pulls anonymously; Chainguard publishes MinIO builds.
IMAGE = os.environ.get("RESTORECHECK_TEST_S3_IMAGE", "cgr.dev/chainguard/minio:latest")
ACCESS_KEY = "restorecheck"
SECRET_KEY = "restorecheck-test-secret"
BUCKET = "backups"
MANY = 1205  # more than one ListObjectsV2 page (1000 keys)


@pytest.fixture(scope="module")
def endpoint() -> Iterator[str]:
    container = (
        DockerContainer(IMAGE)
        .with_command("server /tmp/minio --address :9000")
        .with_env("MINIO_ROOT_USER", ACCESS_KEY)
        .with_env("MINIO_ROOT_PASSWORD", SECRET_KEY)
        .with_exposed_ports(9000)
        .waiting_for(HttpWaitStrategy(9000, "/minio/health/live").with_startup_timeout(120))
    )
    with container:
        yield f"http://{container.get_container_host_ip()}:{container.get_exposed_port(9000)}"


@pytest.fixture(scope="module")
def admin(endpoint: str) -> "S3Client":
    client = boto3.session.Session().client(
        "s3",
        endpoint_url=endpoint,
        region_name="us-east-1",
        aws_access_key_id=ACCESS_KEY,
        aws_secret_access_key=SECRET_KEY,
    )
    client.create_bucket(Bucket=BUCKET)
    return client


@pytest.fixture(scope="module")
def uploaded(admin: "S3Client") -> dict[str, bytes]:
    """Objects written once for the module; tests compare the bucket against this afterwards."""
    objects = {f"many/backup-{index:04d}.dump": f"dump {index}".encode() for index in range(MANY)}
    objects["many/readme.txt"] = b"not a backup"
    objects["many/old/backup-9999.dump"] = b"in a sub-folder"
    objects["shop/shop-2026-12-01.dump"] = b"PGDMP" + os.urandom(2 * 1024 * 1024)
    with ThreadPoolExecutor(max_workers=16) as pool:
        list(
            pool.map(
                lambda item: admin.put_object(Bucket=BUCKET, Key=item[0], Body=item[1]),
                objects.items(),
            )
        )
    # The newest object is written last, in a later second than the rest.
    time.sleep(1.1)
    objects["many/backup-newest.dump"] = b"newest dump"
    admin.put_object(Bucket=BUCKET, Key="many/backup-newest.dump", Body=b"newest dump")
    return objects


def _source(endpoint: str, *, prefix: str, pattern: str, **overrides: str) -> BackupSource:
    config = S3Source.model_validate(
        {
            "type": "s3",
            "bucket": BUCKET,
            "prefix": prefix,
            "pattern": pattern,
            "endpoint_url": endpoint,
            "region": "us-east-1",
            "access_key_id": ACCESS_KEY,
            "secret_access_key": SECRET_KEY,
            **overrides,
        }
    )
    return open_source(config)


def test_newest_backup_across_pages(endpoint: str, uploaded: dict[str, bytes]) -> None:
    ref = _source(endpoint, prefix="many/", pattern="backup-*.dump").latest()
    assert isinstance(ref, BackupRef)
    assert ref.name == "backup-newest.dump"
    assert ref.location == f"s3://{BUCKET}/many/backup-newest.dump"
    assert ref.size == len(b"newest dump")


def test_fetch_downloads_the_exact_bytes(
    endpoint: str, uploaded: dict[str, bytes], tmp_path: Path
) -> None:
    source = _source(endpoint, prefix="shop/", pattern="shop-*.dump")
    ref = source.latest()
    assert isinstance(ref, BackupRef)
    path = source.fetch(ref, tmp_path)
    assert path.read_bytes() == uploaded["shop/shop-2026-12-01.dump"]


def test_no_matching_object(endpoint: str, uploaded: dict[str, bytes]) -> None:
    result = _source(endpoint, prefix="many/", pattern="*.sql.gz").latest()
    assert result == NoBackupFound(f"s3://{BUCKET}/many/ matching *.sql.gz")


def test_wrong_credentials(endpoint: str, uploaded: dict[str, bytes]) -> None:
    wrong = "definitely-not-the-secret"
    source = _source(endpoint, prefix="shop/", pattern="*.dump", secret_access_key=wrong)
    with pytest.raises(
        SourceError,
        match=r"^access denied to s3://backups/shop/ \(SignatureDoesNotMatch, HTTP 403\)$",
    ) as error:
        source.latest()
    assert wrong not in str(error.value)


def test_unknown_bucket(endpoint: str) -> None:
    source = _source(endpoint, prefix="", pattern="*.dump", bucket="no-such-bucket")
    with pytest.raises(SourceError, match=r"^bucket no-such-bucket does not exist$"):
        source.latest()


def test_object_replaced_after_listing(
    endpoint: str, admin: "S3Client", uploaded: dict[str, bytes], tmp_path: Path
) -> None:
    admin.put_object(Bucket=BUCKET, Key="replaced/db.dump", Body=b"first version")
    source = _source(endpoint, prefix="replaced/", pattern="*.dump")
    ref = source.latest()
    assert isinstance(ref, BackupRef)
    time.sleep(1.1)  # S3 times have whole-second precision
    admin.put_object(Bucket=BUCKET, Key="replaced/db.dump", Body=b"second, longer version")
    with pytest.raises(SourceError, match="changed between listing and download"):
        source.fetch(ref, tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_unreachable_endpoint() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    # Nothing listens on the port any more: every attempt is refused at once.
    source = _source(f"http://127.0.0.1:{port}", prefix="", pattern="*.dump")
    with pytest.raises(
        SourceError, match=r"^cannot reach the S3 endpoint \(EndpointConnectionError\)$"
    ):
        source.latest()


def test_the_source_never_wrote_to_the_bucket(
    admin: "S3Client", uploaded: dict[str, bytes]
) -> None:
    # Runs after the other tests in this module (pytest keeps file order).
    keys: set[str] = set()
    for page in admin.get_paginator("list_objects_v2").paginate(Bucket=BUCKET):
        keys.update(item["Key"] for item in page.get("Contents", []))
    assert keys == set(uploaded) | {"replaced/db.dump"}
