"""The docker engine against real PostgreSQL images.

Dumps are made in the test from a seeded PostgreSQL of the same major version, in all three
formats. ``RESTORECHECK_TEST_PG_VERSIONS`` (e.g. ``17`` or ``16,17``) narrows the matrix for quick
local runs.
"""

import gzip
import os
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from pathlib import Path

import docker
import pytest
from docker import DockerClient
from docker.models.containers import Container

from restorecheck.config import DockerRestore
from restorecheck.errors import EngineError, RestoreError, RunTimeoutError
from restorecheck.restore import DockerEngine, RestoredDatabase
from restorecheck.restore.access import Access, RunNetwork, detect_access
from restorecheck.restore.cleanup import find_leftovers, remove_leftovers

pytestmark = pytest.mark.integration

VERSIONS = os.environ.get("RESTORECHECK_TEST_PG_VERSIONS", "14,15,16,17,18,19").split(",")
FORMATS = ["custom", "plain", "plain-gzip"]
DATABASE = "shop"
SEED = """
CREATE ROLE shop_app NOLOGIN;
CREATE TABLE orders (
    id int PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT now(),
    total numeric(10, 2) NOT NULL
);
INSERT INTO orders (id, total) SELECT g, g * 1.5 FROM generate_series(1, 1000) g;
CREATE TABLE customers (id int PRIMARY KEY, email text NOT NULL);
INSERT INTO customers SELECT g, 'customer' || g || '@example.com' FROM generate_series(1, 100) g;
ALTER TABLE orders OWNER TO shop_app;
ALTER TABLE customers OWNER TO shop_app;
"""
# The engine reaches the database at its container IP only where the host can route to it.


@cache
def _access() -> Access:
    """How these tests reach restored databases: as restorecheck would, or, on a host where that
    is impossible (Docker Desktop), on a run network without the reachability check; the tests
    then inspect the database through docker exec only.

    Evaluated when a test first needs it, never while collecting: unit runs import this module
    too and must not depend on Docker.
    """
    client = docker.from_env(timeout=30)
    try:
        return detect_access(client)
    except EngineError:
        return RunNetwork(verify=False)
    finally:
        client.close()


@dataclass(frozen=True)
class Dumps:
    custom: bytes
    plain: bytes

    def as_format(self, backup_format: str) -> bytes:
        if backup_format == "custom":
            return self.custom
        if backup_format == "plain":
            return self.plain
        return gzip.compress(self.plain)


@pytest.fixture(scope="module")
def client() -> Iterator[DockerClient]:
    docker_client = docker.from_env(timeout=300)
    yield docker_client
    docker_client.close()


def _exec(container: Container, command: list[str]) -> bytes:
    result = container.exec_run(command, user="postgres", demux=True)
    # With demux=True docker-py returns (stdout, stderr); the type stubs do not model that.
    output: object = result.output
    assert isinstance(output, tuple)
    stdout, stderr = output
    assert result.exit_code == 0, (stderr or b"").decode()
    return bytes(stdout or b"")


def _labelled(run: str) -> dict[str, str | list[str] | bool]:
    return {"label": f"restorecheck.run_id={run}"}


def _wait_ready(container: Container) -> None:
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if container.exec_run(["pg_isready", "-q", "-h", "127.0.0.1"]).exit_code == 0:
            return
        time.sleep(0.5)
    pytest.fail("the source database did not start")


@pytest.fixture(scope="module")
def dumps(client: DockerClient) -> Callable[[str], Dumps]:
    made: dict[str, Dumps] = {}

    def make(version: str) -> Dumps:
        if version not in made:
            image = f"postgres:{version}-alpine"
            client.images.pull(image)
            container = client.containers.run(
                image,
                detach=True,
                environment={"POSTGRES_PASSWORD": "source", "POSTGRES_DB": DATABASE},
                labels={"restorecheck.test": "source"},
            )
            try:
                _wait_ready(container)
                _exec(
                    container, ["psql", "-X", "-v", "ON_ERROR_STOP=1", "-d", DATABASE, "-c", SEED]
                )
                made[version] = Dumps(
                    custom=_exec(container, ["pg_dump", "-Fc", DATABASE]),
                    plain=_exec(container, ["pg_dump", DATABASE]),
                )
            finally:
                container.remove(force=True, v=True)
        return made[version]

    return make


@pytest.fixture
def run_id(client: DockerClient) -> Iterator[str]:
    """A fresh run id; afterwards nothing labelled with it may be left."""
    run = uuid.uuid4().hex
    yield run
    label = _labelled(run)
    assert client.containers.list(all=True, filters=label) == []
    assert client.networks.list(filters=label) == []
    assert client.volumes.list(filters=label) == []


def _engine(version: str = "17", **settings: object) -> DockerEngine:
    config = DockerRestore.model_validate(
        {"postgres_image": f"postgres:{version}-alpine", "database": DATABASE, **settings}
    )
    return DockerEngine(config, access=_access())


def _backup(tmp_path: Path, content: bytes) -> Path:
    path = tmp_path / "backup"
    path.write_bytes(content)
    return path


def _query(client: DockerClient, run_id: str, sql: str) -> str:
    [container] = client.containers.list(filters=_labelled(run_id))
    return _exec(container, ["psql", "-XtAc", sql, DATABASE]).decode().strip()


@pytest.mark.parametrize("backup_format", FORMATS)
@pytest.mark.parametrize("version", VERSIONS)
def test_restore(
    client: DockerClient,
    dumps: Callable[[str], Dumps],
    run_id: str,
    tmp_path: Path,
    version: str,
    backup_format: str,
) -> None:
    backup = _backup(tmp_path, dumps(version).as_format(backup_format))
    engine = _engine(version, roles=["shop_app"])
    with engine.restore(backup, backup_format="auto", target="shop", run_id=run_id) as database:
        assert isinstance(database, RestoredDatabase)
        assert database.format == backup_format
        assert database.warnings == ()
        assert database.server_version.split(".")[0] == version
        assert _query(client, run_id, "select count(*) from orders") == "1000"
        assert _query(client, run_id, "select count(*) from customers") == "100"
        owner = "select tableowner from pg_tables where tablename = 'orders'"
        assert _query(client, run_id, owner) == "shop_app"


@pytest.mark.parametrize("backup_format", ["custom", "plain"])
def test_missing_role_is_only_a_warning(
    client: DockerClient,
    dumps: Callable[[str], Dumps],
    run_id: str,
    tmp_path: Path,
    backup_format: str,
) -> None:
    backup = _backup(tmp_path, dumps(VERSIONS[-1]).as_format(backup_format))
    engine = _engine(VERSIONS[-1])
    with engine.restore(backup, backup_format="auto", target="shop", run_id=run_id) as database:
        assert any('role "shop_app" does not exist' in warning for warning in database.warnings)
        assert _query(client, run_id, "select count(*) from orders") == "1000"


def test_no_owner_skips_ownership(
    client: DockerClient, dumps: Callable[[str], Dumps], run_id: str, tmp_path: Path
) -> None:
    backup = _backup(tmp_path, dumps(VERSIONS[-1]).custom)
    engine = _engine(VERSIONS[-1], no_owner=True)
    with engine.restore(backup, backup_format="auto", target="shop", run_id=run_id) as database:
        assert database.warnings == ()
        owner = "select tableowner from pg_tables where tablename = 'orders'"
        assert _query(client, run_id, owner) == "postgres"


def test_volume_instead_of_tmpfs(
    dumps: Callable[[str], Dumps], run_id: str, tmp_path: Path
) -> None:
    backup = _backup(tmp_path, dumps(VERSIONS[-1]).custom)
    engine = _engine(VERSIONS[-1], roles=["shop_app"], tmpfs=False)
    with engine.restore(backup, backup_format="auto", target="shop", run_id=run_id) as database:
        assert database.warnings == ()


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda dumps: b"PGDMP" + os.urandom(4096), "could not be restored"),
        (lambda dumps: dumps.custom[: len(dumps.custom) // 2], "could not be restored"),
        (
            lambda dumps: b"CREATE TABLE ok (id int);\nCREAT TABLE broken (id int);\n",
            "syntax error",
        ),
        (lambda dumps: b"\x1f\x8b" + os.urandom(64), "could not be restored"),
        (lambda dumps: b"", "the backup file is empty"),
    ],
    ids=["corrupt-custom", "truncated-custom", "plain-syntax-error", "not-really-gzip", "empty"],
)
def test_bad_backups_fail_the_restore(
    dumps: Callable[[str], Dumps],
    run_id: str,
    tmp_path: Path,
    make: Callable[[Dumps], bytes],
    message: str,
) -> None:
    backup = _backup(tmp_path, make(dumps(VERSIONS[-1])))
    engine = _engine(VERSIONS[-1])
    with (
        pytest.raises(RestoreError, match=message),
        engine.restore(backup, backup_format="auto", target="shop", run_id=run_id),
    ):
        pytest.fail("a bad backup must not be restored")


def test_timeout_stops_the_restore(run_id: str, tmp_path: Path) -> None:
    backup = _backup(tmp_path, b"SELECT pg_sleep(120);\n")
    engine = _engine(VERSIONS[-1], timeout="15s")
    started = time.monotonic()
    with (
        pytest.raises(RunTimeoutError, match="did not finish within 0:00:15"),
        engine.restore(backup, backup_format="auto", target="shop", run_id=run_id),
    ):
        pytest.fail("the restore must time out")
    assert time.monotonic() - started < 60


def test_cleanup_removes_leftovers(client: DockerClient) -> None:
    run = uuid.uuid4().hex
    labels = {"restorecheck.managed": "true", "restorecheck.run_id": run}
    network = client.networks.create(f"restorecheck-leftover-{run[:12]}", labels=labels)
    container = client.containers.run(
        f"postgres:{VERSIONS[-1]}-alpine",
        ["sleep", "300"],
        entrypoint="",
        detach=True,
        labels=labels,
        name=f"restorecheck-leftover-{run[:12]}",
    )
    ours = [
        item for item in find_leftovers(client, now=datetime.now(tz=UTC)) if run[:12] in item.name
    ]
    assert {item.kind for item in ours} == {"container", "network"}
    assert remove_leftovers(client, ours) == []
    label = _labelled(run)
    assert client.containers.list(all=True, filters=label) == []
    assert client.networks.list(filters=label) == []
    assert container.id is not None
    assert network.id is not None
