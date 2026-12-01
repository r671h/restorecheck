import io
import itertools
import json
import tarfile
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
import structlog
from docker import DockerClient
from docker.errors import APIError, DockerException
from pydantic import SecretStr

from restorecheck.config import DockerRestore
from restorecheck.errors import EngineError, RestoreError, RunTimeoutError
from restorecheck.logging import LogFormat, LogLevel, configure_logging
from restorecheck.restore import docker_engine
from restorecheck.restore.access import RunNetwork, SharedNamespace
from restorecheck.restore.docker_engine import (
    BACKUP_PATH,
    DockerEngine,
    Placement,
    container_spec,
    restore_command,
    role_statement,
    tar_stream,
)
from tests.unit.restore.fakes import FakeClient, FakeContainer, Reply, default_handler

CONTAINER_ID = "a" * 64
RUN_ID = "0123456789abcdef"


def _config(**overrides: object) -> DockerRestore:
    return DockerRestore.model_validate({"timeout": "10m", **overrides})


# Pure builders -----------------------------------------------------------------------------------


def test_container_spec_on_a_run_network() -> None:
    password = SecretStr("pw")
    spec = container_spec(
        _config(memory_limit="2g", cpus=1.5),
        target="shop-db",
        run_id=RUN_ID,
        password=password,
        placement=Placement(RunNetwork(), 5432, network="restorecheck-shop-db-0123456789ab"),
    )
    assert "ports" not in spec
    assert "publish_all_ports" not in spec
    assert spec["name"] == "restorecheck-shop-db-0123456789ab"
    assert spec["labels"] == {
        "restorecheck.managed": "true",
        "restorecheck.run_id": RUN_ID,
        "restorecheck.target": "shop-db",
    }
    assert spec["network"] == "restorecheck-shop-db-0123456789ab"
    assert "network_mode" not in spec
    assert spec["mem_limit"] == 2 * 1024**3
    assert spec["nano_cpus"] == 1_500_000_000
    assert spec["pids_limit"] == 1024
    assert spec["cap_drop"] == ["ALL"]
    assert spec["cap_add"] == ["CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"]
    assert spec["security_opt"] == ["no-new-privileges:true"]
    assert spec["tmpfs"] == {"/var/lib/restorecheck": "rw,nosuid,nodev,noexec"}
    environment = cast("dict[str, str]", spec["environment"])
    assert environment["POSTGRES_PASSWORD"] == "pw"
    assert environment["PGDATA"] == "/var/lib/restorecheck/pgdata"
    assert environment["PGPORT"] == "5432"
    assert "listen_addresses=*" in cast("list[str]", spec["command"])


def test_container_spec_in_a_shared_namespace_with_a_volume() -> None:
    spec = container_spec(
        _config(tmpfs=False),
        target="t",
        run_id=RUN_ID,
        password=SecretStr("pw"),
        placement=Placement(SharedNamespace(CONTAINER_ID), 23456, volume="vol"),
    )
    assert spec["network_mode"] == f"container:{CONTAINER_ID}"
    assert "network" not in spec
    assert "listen_addresses=127.0.0.1" in cast("list[str]", spec["command"])
    assert cast("dict[str, str]", spec["environment"])["PGPORT"] == "23456"
    assert spec["volumes"] == {"vol": {"bind": "/var/lib/restorecheck", "mode": "rw"}}
    assert "tmpfs" not in spec


def test_restore_commands() -> None:
    assert restore_command("custom", database="shop", no_owner=False) == [
        "pg_restore",
        "--no-password",
        "--dbname",
        "shop",
        BACKUP_PATH,
    ]
    assert "--no-owner" in restore_command("custom", database="shop", no_owner=True)
    plain = restore_command("plain", database="shop", no_owner=False)
    assert plain[:2] == ["psql", "-X"]
    assert plain[-2:] == ["-f", BACKUP_PATH]
    assert "ON_ERROR_STOP=1" not in plain
    gzipped = restore_command("plain-gzip", database="shop", no_owner=False)
    assert gzipped[:3] == ["bash", "-o", "pipefail"]
    assert gzipped[4] == (
        f"gunzip -c {BACKUP_PATH} | psql -X -q --no-password -o /dev/null --dbname shop"
    )


def test_role_statement_quotes_and_tolerates_existing_roles() -> None:
    statement = role_statement("shop_app")
    assert 'CREATE ROLE "shop_app" NOLOGIN' in statement
    assert "duplicate_object" in statement


def test_tar_stream_is_a_valid_archive(tmp_path: Path) -> None:
    backup = tmp_path / "backup.dump"
    content = b"PGDMP" + bytes(range(256)) * 5000
    backup.write_bytes(content)
    with tarfile.open(fileobj=io.BytesIO(b"".join(tar_stream(backup)))) as archive:
        member = archive.getmember("restorecheck/backup")
        assert member.mode == 0o644
        extracted = archive.extractfile(member)
        assert extracted is not None
        assert extracted.read() == content


def test_tar_stream_notices_a_changing_file(tmp_path: Path) -> None:
    backup = tmp_path / "backup.dump"
    backup.write_bytes(b"x" * 10)
    stream = tar_stream(backup)
    next(stream)
    next(stream)
    backup.write_bytes(b"x" * 20)
    with pytest.raises(EngineError, match="changed while it was copied"):
        list(stream)


# Lifecycle with a fake Docker --------------------------------------------------------------------


@pytest.fixture
def backup(tmp_path: Path) -> Path:
    path = tmp_path / "backup.sql"
    path.write_bytes(b"CREATE TABLE t (id int);\n")
    return path


def _engine(client: FakeClient, config: DockerRestore | None = None, **kwargs: Any) -> DockerEngine:
    kwargs.setdefault("access", RunNetwork(verify=False))
    kwargs.setdefault("sleep", lambda _seconds: None)
    return DockerEngine(
        config or _config(),
        client_factory=lambda _timeout: cast("DockerClient", client),
        **kwargs,
    )


def _restore(engine: DockerEngine, backup: Path) -> Any:
    return engine.restore(backup, backup_format="auto", target="shop-db", run_id=RUN_ID)


def _assert_cleaned_up(client: FakeClient) -> None:
    assert all(container.removed for container in client.containers.created)
    assert all(network.removed for network in client.networks.created)
    assert all(volume.removed for volume in client.volumes.created)
    assert client.closed


def test_successful_restore(backup: Path) -> None:
    def handler(command: list[str]) -> Reply:
        if command[0] == "psql" and "-f" in command:
            return 0, b"", b'psql:x:3: ERROR:  role "shop_app" does not exist\n'
        return default_handler(command)

    client = FakeClient(handler)
    with _restore(_engine(client, _config(roles=["shop_app"])), backup) as database:
        [container] = client.containers.created
        assert not container.removed
        assert database.host == "172.18.0.2"
        assert database.port == 5432
        assert database.database == "restorecheck"
        assert database.user == "postgres"
        assert database.format == "plain"
        assert database.server_version == "17.12"
        assert database.warnings == ('role "shop_app" does not exist',)
        assert database.password.get_secret_value() not in repr(database)
        assert database.dsn.get_secret_value().startswith("postgresql://postgres:")
        assert database.dsn.get_secret_value().endswith("@172.18.0.2:5432/restorecheck")
    _assert_cleaned_up(client)
    assert container.archive.startswith(b"restorecheck")
    commands = [command[0] for command in container.commands]
    assert commands == ["pg_isready", "psql", "psql", "psql"]
    assert 'CREATE ROLE "shop_app"' in container.commands[1][-1]


def test_failed_restore_raises_and_cleans_up(backup: Path) -> None:
    def handler(command: list[str]) -> Reply:
        if command[0] == "psql" and "-f" in command:
            return 0, b"", b'psql:x:1: ERROR:  syntax error at or near "CREAT"\n'
        return default_handler(command)

    client = FakeClient(handler)
    with pytest.raises(RestoreError, match=r'could not be restored: syntax error at or near "…"$'):
        _restore(_engine(client), backup).__enter__()
    _assert_cleaned_up(client)


def test_errors_of_the_caller_pass_through_and_clean_up(backup: Path) -> None:
    client = FakeClient()
    with pytest.raises(OSError, match="checks failed"), _restore(_engine(client), backup):
        raise OSError("checks failed")
    _assert_cleaned_up(client)


def test_ctrl_c_cleans_up(backup: Path) -> None:
    client = FakeClient()
    with pytest.raises(KeyboardInterrupt), _restore(_engine(client), backup):
        raise KeyboardInterrupt
    _assert_cleaned_up(client)


def test_watchdog_stops_a_restore_that_takes_too_long(backup: Path) -> None:
    client = FakeClient()

    def slow_restore(command: list[str]) -> Reply:
        if command[0] == "psql" and "-f" in command:
            container = client.containers.created[-1]
            assert container.killed.wait(timeout=10), "the watchdog did not fire"
            return 137, b"", b"FATAL:  terminating connection due to administrator command\n"
        return default_handler(command)

    client.handler = slow_restore
    with pytest.raises(RunTimeoutError, match="did not finish within 0:00:01"):
        _restore(_engine(client, _config(timeout="1s")), backup).__enter__()
    _assert_cleaned_up(client)


def test_deadline_is_checked_between_steps(backup: Path) -> None:
    clock = itertools.chain([0.0], itertools.repeat(10_000.0))
    client = FakeClient()
    engine = _engine(client, clock=lambda: next(clock))
    with pytest.raises(RunTimeoutError):
        _restore(engine, backup).__enter__()
    assert client.containers.created == []
    assert client.closed


def _checks_outlive_the_timeout(client: FakeClient, backup: Path) -> None:
    with _restore(_engine(client, _config(timeout="1s")), backup):
        assert client.containers.created[-1].killed.wait(timeout=10)
        raise ConnectionError("server closed the connection")


def test_timeout_during_the_checks(backup: Path) -> None:
    client = FakeClient()
    with pytest.raises(RunTimeoutError):
        _checks_outlive_the_timeout(client, backup)
    _assert_cleaned_up(client)


def test_container_that_dies_while_starting(backup: Path) -> None:
    client = FakeClient(
        lambda command: (2, b"", b"") if command[0] == "pg_isready" else (0, b"", b"")
    )

    def dies(container: FakeContainer) -> None:
        container.status = "exited"
        container.attrs["State"]["ExitCode"] = 1
        container.log_text = (
            b"FATAL:  could not create shared memory segment\n"
            b"STATEMENT:  INSERT INTO t VALUES ('4111')\n"
        )

    client.prepare = dies
    with pytest.raises(
        EngineError, match=r"stopped \(exit code 1\): FATAL:  could not create"
    ) as error:
        _restore(_engine(client), backup).__enter__()
    assert "4111" not in str(error.value)
    _assert_cleaned_up(client)


def test_waits_until_ready(backup: Path) -> None:
    answers = iter([2, 2, 0])
    client = FakeClient(
        lambda command: (
            (next(answers), b"", b"") if command[0] == "pg_isready" else default_handler(command)
        )
    )
    with _restore(_engine(client), backup):
        pass
    pings = [c for c in client.containers.created[0].commands if c[0] == "pg_isready"]
    assert len(pings) == 3


def test_out_of_memory_is_an_engine_error(backup: Path) -> None:
    client = FakeClient()

    def oom_during_restore(command: list[str]) -> Reply:
        if command[0] == "psql" and "-f" in command:
            container = client.containers.created[-1]
            container.attrs["State"]["OOMKilled"] = True
            container.status = "exited"
            return 137, b"", b""
        return default_handler(command)

    client.handler = oom_during_restore
    with pytest.raises(EngineError, match="ran out of memory"):
        _restore(_engine(client), backup).__enter__()
    _assert_cleaned_up(client)


def test_docker_api_failure_is_an_engine_error(backup: Path) -> None:
    client = FakeClient()
    client.run_error = APIError("no space left on device")
    with pytest.raises(EngineError, match=r"Docker failed during the restore \(APIError\)"):
        _restore(_engine(client), backup).__enter__()
    _assert_cleaned_up(client)


def test_missing_image_is_pulled(backup: Path) -> None:
    client = FakeClient()
    client.image_present = False
    with _restore(_engine(client), backup):
        pass
    assert client.images.pulled == ["postgres:17-alpine"]


def test_failed_pull_is_an_engine_error(backup: Path) -> None:
    client = FakeClient()
    client.image_present = False
    client.pull_error = APIError("pull access denied")
    with pytest.raises(EngineError, match=r"cannot pull image postgres:17-alpine \(APIError\)"):
        _restore(_engine(client), backup).__enter__()


def test_role_creation_failure_is_an_engine_error(backup: Path) -> None:
    def handler(command: list[str]) -> Reply:
        if command[0] == "psql" and "CREATE ROLE" in command[-1]:
            return 1, b"", b"ERROR:  permission denied to create role\n"
        return default_handler(command)

    client = FakeClient(handler)
    with pytest.raises(EngineError, match="preparing the database failed"):
        _restore(_engine(client, _config(roles=["app"])), backup).__enter__()
    _assert_cleaned_up(client)


def test_volume_instead_of_tmpfs(backup: Path) -> None:
    client = FakeClient()
    with _restore(_engine(client, _config(tmpfs=False)), backup):
        [volume] = client.volumes.created
        assert volume.labels["restorecheck.managed"] == "true"
    _assert_cleaned_up(client)


def test_shared_namespace(backup: Path) -> None:
    client = FakeClient()
    engine = _engine(client, access=SharedNamespace(CONTAINER_ID))
    with _restore(engine, backup) as database:
        assert database.host == "127.0.0.1"
        assert 20000 <= database.port < 60000
    assert client.networks.created == []
    assert client.containers.created[0].spec["network_mode"] == f"container:{CONTAINER_ID}"


def test_reachability_is_verified(backup: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(address: tuple[str, int], timeout: float) -> None:
        raise ConnectionRefusedError

    monkeypatch.setattr("restorecheck.restore.docker_engine.socket.create_connection", refuse)
    client = FakeClient()
    with pytest.raises(EngineError, match="not reachable at its container address"):
        _restore(_engine(client, access=RunNetwork(verify=True)), backup).__enter__()
    _assert_cleaned_up(client)


def test_reachable_database(backup: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[tuple[str, int]] = []

    class _Connection:
        def __enter__(self) -> "_Connection":
            return self

        def __exit__(self, *_exc: object) -> None:
            pass

    def accept(address: tuple[str, int], timeout: float) -> _Connection:
        opened.append(address)
        return _Connection()

    monkeypatch.setattr("restorecheck.restore.docker_engine.socket.create_connection", accept)
    with _restore(_engine(FakeClient(), access=RunNetwork(verify=True)), backup):
        pass
    assert opened == [("172.18.0.2", 5432)]


def test_removal_failures_are_logged_not_raised(backup: Path) -> None:
    stream = io.StringIO()
    configure_logging(LogLevel.INFO, LogFormat.JSON, stream)
    client = FakeClient()
    client.fail_removal = True
    with _restore(_engine(client), backup):
        pass
    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    failures = [
        event for event in events if event["event"] == "could not remove a restore resource"
    ]
    assert [(event["kind"], event["id"]) for event in failures] == [("container", "c0ffee")]
    structlog.reset_defaults()


def test_access_is_detected_when_not_given(
    backup: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("restorecheck.restore.access.MOUNTINFO", tmp_path / "absent")
    monkeypatch.setattr("restorecheck.restore.access.sys.platform", "linux")
    calls: list[object] = []

    def detect(client: object) -> RunNetwork:
        calls.append(client)
        return RunNetwork(verify=False)

    monkeypatch.setattr(docker_engine, "detect_access", detect)
    client = FakeClient()
    engine = DockerEngine(
        _config(),
        client_factory=lambda _timeout: cast("DockerClient", client),
        sleep=lambda _seconds: None,
    )
    with _restore(engine, backup):
        pass
    assert calls == [client]


def test_client_gets_more_time_than_the_restore(backup: Path) -> None:
    timeouts: list[timedelta] = []
    client = FakeClient()

    def factory(timeout: timedelta) -> DockerClient:
        timeouts.append(timeout)
        return cast("DockerClient", client)

    engine = DockerEngine(
        _config(timeout="10m"),
        client_factory=factory,
        access=RunNetwork(verify=False),
        sleep=lambda _seconds: None,
    )
    with _restore(engine, backup):
        pass
    assert timeouts == [timedelta(minutes=11)]


def test_connect_maps_docker_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable(timeout: int) -> Iterator[None]:
        raise DockerException("Error while fetching server API version")

    monkeypatch.setattr("restorecheck.restore.docker_engine.docker.from_env", unavailable)
    with pytest.raises(EngineError, match=r"^Docker is not reachable \(DockerException\)$"):
        docker_engine.connect(timedelta(seconds=5))
