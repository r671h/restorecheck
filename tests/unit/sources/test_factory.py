from pathlib import Path
from typing import Any

import pytest

from restorecheck.config import LocalSource, S3Source
from restorecheck.errors import SourceError
from restorecheck.sources import open_source
from restorecheck.sources.local import LocalBackupSource
from restorecheck.sources.s3 import S3BackupSource, make_s3_client

LOCAL = LocalSource.model_validate({"type": "local", "path": "/b", "pattern": "*.dump"})
S3 = S3Source.model_validate({"type": "s3", "bucket": "backups", "pattern": "*.dump"})
S3_CUSTOM = S3Source.model_validate(
    {
        "type": "s3",
        "bucket": "backups",
        "pattern": "*.dump",
        "endpoint_url": "http://minio:9000",
        "region": "eu-central-1",
        "access_key_id": "AKIAEXAMPLE",
        "secret_access_key": "secret",
        "session_token": "token",
    }
)


@pytest.fixture(autouse=True)
def _no_host_aws_setup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep the developer's own AWS profiles and environment out of these tests."""
    for name in ("AWS_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "no-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no-credentials"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


def test_open_source_builds_the_configured_kind() -> None:
    assert isinstance(open_source(LOCAL), LocalBackupSource)
    built: list[S3Source] = []

    def factory(config: S3Source) -> Any:  # Any: the fake client is never called
        built.append(config)
        return object()

    assert isinstance(open_source(S3, s3_client_factory=factory), S3BackupSource)
    assert built == [S3]


def test_s3_client_timeouts_retries_and_endpoint() -> None:
    client = make_s3_client(S3_CUSTOM)
    config = client.meta.config
    assert client.meta.endpoint_url == "http://minio:9000"
    assert client.meta.region_name == "eu-central-1"
    assert (_option(config, "connect_timeout"), _option(config, "read_timeout")) == (10, 60)
    assert _option(config, "retries") == {"mode": "standard", "total_max_attempts": 5}
    assert _option(config, "s3") == {"addressing_style": "path"}
    assert str(_option(config, "user_agent_extra")).startswith("restorecheck/")


def test_s3_client_on_aws_uses_automatic_addressing() -> None:
    assert _option(make_s3_client(S3).meta.config, "s3") == {"addressing_style": "auto"}


def _option(config: object, name: str) -> object:
    # botocore sets Config options as attributes at run time; the type stubs do not declare them.
    return getattr(config, name)


def test_s3_client_setup_errors_are_source_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_PROFILE", "does-not-exist")
    with pytest.raises(SourceError, match=r"^cannot set up the S3 client \(ProfileNotFound\)$"):
        make_s3_client(S3)


def test_s3_client_gets_the_configured_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class _Session:
        def client(self, service: str, **kwargs: Any) -> object:
            captured.update(kwargs, service=service)
            return object()

    monkeypatch.setattr("restorecheck.sources.s3.boto3.session.Session", _Session)
    make_s3_client(S3_CUSTOM)
    assert captured["service"] == "s3"
    assert captured["aws_access_key_id"] == "AKIAEXAMPLE"
    assert captured["aws_secret_access_key"] == "secret"
    assert captured["aws_session_token"] == "token"


def test_s3_client_without_credentials_uses_the_aws_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class _Session:
        def client(self, service: str, **kwargs: Any) -> object:
            captured.update(kwargs)
            return object()

    monkeypatch.setattr("restorecheck.sources.s3.boto3.session.Session", _Session)
    make_s3_client(S3)
    assert captured["aws_access_key_id"] is None
    assert captured["aws_secret_access_key"] is None
    assert captured["endpoint_url"] is None
