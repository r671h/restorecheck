import io
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import boto3
import pytest
from botocore.exceptions import BotoCoreError, EndpointConnectionError, NoCredentialsError
from botocore.response import StreamingBody
from botocore.stub import Stubber

from restorecheck.config import S3Source
from restorecheck.errors import SourceError
from restorecheck.sources.base import BackupRef, NoBackupFound
from restorecheck.sources.s3 import S3BackupSource

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

SECRET = "wJalrXUtnFEMI-very-secret"
T0 = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)
CONFIG = S3Source.model_validate(
    {
        "type": "s3",
        "bucket": "backups",
        "prefix": "shop/",
        "pattern": "shop-*.dump",
        "access_key_id": "AKIAEXAMPLE",
        "secret_access_key": SECRET,
    }
)


@pytest.fixture
def client() -> "S3Client":
    # A real client that never sends a request: every call is answered by the stubber.
    return boto3.session.Session().client(
        "s3",
        region_name="us-east-1",
        aws_access_key_id="AKIAEXAMPLE",
        aws_secret_access_key=SECRET,
    )


@pytest.fixture
def stubber(client: "S3Client") -> Iterator[Stubber]:
    with Stubber(client) as stub:
        yield stub
        stub.assert_no_pending_responses()


def _object(key: str, modified_at: datetime = T0, size: int = 5) -> dict[str, Any]:
    return {"Key": key, "LastModified": modified_at, "Size": size, "ETag": '"e"'}


def _page(*objects: dict[str, Any], next_token: str | None = None) -> dict[str, Any]:
    page: dict[str, Any] = {"Contents": list(objects), "IsTruncated": next_token is not None}
    if next_token:
        page["NextContinuationToken"] = next_token
    return page


def _list_params(token: str | None = None) -> dict[str, str]:
    params = {"Bucket": "backups", "Prefix": "shop/"}
    if token:
        params["ContinuationToken"] = token
    return params


def test_newest_match_across_pages(client: "S3Client", stubber: Stubber) -> None:
    stubber.add_response(
        "list_objects_v2",
        _page(
            _object("shop/shop-1.dump", T0),
            _object("shop/notes.txt", T0 + timedelta(hours=9)),
            next_token="page-2",
        ),
        _list_params(),
    )
    stubber.add_response(
        "list_objects_v2",
        _page(
            _object("shop/shop-2.dump", T0 + timedelta(hours=1), size=42),
            _object("shop/old/shop-9.dump", T0 + timedelta(hours=8)),
            _object("shop/shop-x.dump/", T0 + timedelta(hours=7)),
        ),
        _list_params("page-2"),
    )

    ref = S3BackupSource(CONFIG, client).latest()

    assert ref == BackupRef(
        name="shop-2.dump",
        size=42,
        modified_at=T0 + timedelta(hours=1),
        location="s3://backups/shop/shop-2.dump",
    )


def test_empty_prefix_is_no_backup_found(client: "S3Client", stubber: Stubber) -> None:
    stubber.add_response("list_objects_v2", {"IsTruncated": False}, _list_params())
    assert S3BackupSource(CONFIG, client).latest() == NoBackupFound(
        "s3://backups/shop/ matching shop-*.dump"
    )


@pytest.mark.parametrize(
    ("code", "status", "message"),
    [
        ("AccessDenied", 403, r"^access denied to s3://backups/shop/ \(AccessDenied, HTTP 403\)$"),
        ("InvalidAccessKeyId", 403, r"^access denied to s3://backups/shop/ \(InvalidAccessKeyId"),
        ("SignatureDoesNotMatch", 403, r"^access denied .*SignatureDoesNotMatch"),
        ("NoSuchBucket", 404, r"^bucket backups does not exist$"),
        ("SlowDown", 503, r"^S3 request for s3://backups/shop/ failed \(SlowDown, HTTP 503\)$"),
    ],
)
def test_list_errors_are_source_errors_without_secrets(
    client: "S3Client", stubber: Stubber, code: str, status: int, message: str
) -> None:
    stubber.add_client_error(
        "list_objects_v2",
        service_error_code=code,
        service_message=f"server said no to {SECRET}",
        http_status_code=status,
    )
    with pytest.raises(SourceError, match=message) as error:
        S3BackupSource(CONFIG, client).latest()
    assert SECRET not in str(error.value)


class _FailingClient:
    """Stands in for a client whose transport fails before any HTTP response."""

    def __init__(self, error: BotoCoreError) -> None:
        self._error = error

    def get_paginator(self, _name: str) -> "_FailingClient":
        return self

    def paginate(self, **_params: str) -> Iterator[dict[str, Any]]:
        raise self._error

    def get_object(self, **_params: object) -> dict[str, Any]:
        raise self._error


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (
            EndpointConnectionError(endpoint_url=f"http://user:{SECRET}@minio:9000"),
            r"^cannot reach the S3 endpoint \(EndpointConnectionError\)$",
        ),
        (NoCredentialsError(), r"^no S3 credentials found"),
    ],
)
def test_transport_errors_are_source_errors(
    error: BotoCoreError, message: str, tmp_path: Path
) -> None:
    source = S3BackupSource(CONFIG, cast("S3Client", _FailingClient(error)))
    with pytest.raises(SourceError, match=message) as listed:
        source.latest()
    assert SECRET not in str(listed.value)
    with pytest.raises(SourceError, match=message):
        source.fetch(_ref(), tmp_path)
    assert list(tmp_path.iterdir()) == []


# fetch -------------------------------------------------------------------------------------------


def _ref(size: int = 11) -> BackupRef:
    return BackupRef(
        name="shop-2.dump", size=size, modified_at=T0, location="s3://backups/shop/shop-2.dump"
    )


def _get_params() -> dict[str, object]:
    return {"Bucket": "backups", "Key": "shop/shop-2.dump", "IfUnmodifiedSince": T0}


def _body(data: bytes) -> dict[str, object]:
    return {"Body": StreamingBody(io.BytesIO(data), len(data)), "ContentLength": len(data)}


def test_fetch_streams_the_object(client: "S3Client", stubber: Stubber, tmp_path: Path) -> None:
    stubber.add_response("get_object", _body(b"PGDMP-bytes"), _get_params())
    path = S3BackupSource(CONFIG, client).fetch(_ref(), tmp_path)
    assert path == tmp_path / "shop-2.dump"
    assert path.read_bytes() == b"PGDMP-bytes"


def test_fetch_checks_the_size(client: "S3Client", stubber: Stubber, tmp_path: Path) -> None:
    stubber.add_response("get_object", _body(b"short"), _get_params())
    with pytest.raises(
        SourceError, match=r"downloaded 5 bytes of shop-2\.dump, but 11 were listed"
    ):
        S3BackupSource(CONFIG, client).fetch(_ref(), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_fetch_detects_a_replaced_object(
    client: "S3Client", stubber: Stubber, tmp_path: Path
) -> None:
    stubber.add_client_error(
        "get_object", service_error_code="PreconditionFailed", http_status_code=412
    )
    with pytest.raises(SourceError, match="changed between listing and download"):
        S3BackupSource(CONFIG, client).fetch(_ref(), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_fetch_maps_other_errors(client: "S3Client", stubber: Stubber, tmp_path: Path) -> None:
    stubber.add_client_error("get_object", service_error_code="AccessDenied", http_status_code=403)
    with pytest.raises(SourceError, match="access denied"):
        S3BackupSource(CONFIG, client).fetch(_ref(), tmp_path)
    assert list(tmp_path.iterdir()) == []


class _FullDisk(io.BytesIO):
    def write(self, data: object) -> int:
        raise OSError(28, "No space left on device")


def test_fetch_reports_local_write_errors(
    client: "S3Client", stubber: Stubber, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stubber.add_response("get_object", _body(b"PGDMP-bytes"), _get_params())
    monkeypatch.setattr("restorecheck.sources.s3.open_destination", lambda _dir, _name: _FullDisk())
    with pytest.raises(SourceError, match="No space left on device"):
        S3BackupSource(CONFIG, client).fetch(_ref(), tmp_path)


def test_fetch_refuses_a_reference_from_another_source(client: "S3Client", tmp_path: Path) -> None:
    foreign = BackupRef(name="x", size=1, modified_at=T0, location="s3://other/x")
    with pytest.raises(ValueError, match="does not belong"):
        S3BackupSource(CONFIG, client).fetch(foreign, tmp_path)
