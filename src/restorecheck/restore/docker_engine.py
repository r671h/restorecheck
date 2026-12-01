"""The ``docker`` restore engine: a throwaway PostgreSQL container per restore (SPEC §6).

Safety rules this module keeps:

- every container, network and volume it creates carries ``restorecheck.managed=true`` and the run
  id, and is removed in ``finally``, also after errors, timeouts and Ctrl+C;
- no port is ever published (see `restorecheck.restore.access` for how the database is reached);
- memory, CPU and process limits apply, capabilities are reduced to what the image's entrypoint
  needs, and the password is random for every restore;
- restore commands run inside the container, so the client tools always match the server version
  and restorecheck needs no PostgreSQL client of its own.
"""

import secrets
import shlex
import socket
import tarfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Final

import docker
import structlog
from docker import DockerClient
from docker.errors import DockerException, ImageNotFound, NotFound
from docker.models.containers import Container
from docker.models.networks import Network
from docker.models.volumes import Volume
from pydantic import SecretStr
from requests.exceptions import RequestException

from restorecheck.config import DockerRestore
from restorecheck.config.models import BackupFormat
from restorecheck.errors import EngineError, RestoreError, RunTimeoutError
from restorecheck.restore.access import Access, SharedNamespace, detect_access
from restorecheck.restore.base import ResolvedFormat, RestoredDatabase
from restorecheck.restore.formats import resolve_format
from restorecheck.restore.output import classify, summarise_log
from restorecheck.sources.base import CHUNK_SIZE

_log = structlog.get_logger(__name__)

MANAGED_LABEL: Final = "restorecheck.managed"
RUN_ID_LABEL: Final = "restorecheck.run_id"
TARGET_LABEL: Final = "restorecheck.target"

SUPERUSER: Final = "postgres"
DATA_DIR: Final = "/var/lib/restorecheck"
# Set explicitly because images disagree: /var/lib/postgresql/data up to 17, a versioned path later.
PGDATA: Final = f"{DATA_DIR}/pgdata"
# Paths inside the throwaway container, not on the host running restorecheck.
ARCHIVE_ROOT: Final = "/tmp"  # noqa: S108
BACKUP_PATH: Final = f"{ARCHIVE_ROOT}/restorecheck/backup"
BRIDGE_PORT: Final = 5432
# The image's entrypoint creates the data directory, changes its owner and drops to the postgres
# user; nothing else is needed.
CAPABILITIES: Final = ("CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID")
PIDS_LIMIT: Final = 1024
POLL_INTERVAL: Final = 0.5
# Extra time for Docker API calls on top of the restore timeout, so that the watchdog, not an
# HTTP timeout, ends a slow restore.
API_TIMEOUT_MARGIN: Final = timedelta(seconds=60)
REACHABILITY_TIMEOUT: Final = 5.0
LOG_TAIL: Final = 20
_SHARED_PORTS: Final = (20000, 60000)

ClientFactory = Callable[[timedelta], DockerClient]


def connect(timeout: timedelta) -> DockerClient:
    """A Docker client from the environment (``DOCKER_HOST`` or the default socket)."""
    try:
        return docker.from_env(timeout=int(timeout.total_seconds()))
    except DockerException as exc:
        raise EngineError(f"Docker is not reachable ({type(exc).__name__})") from exc


def labels(target: str, run_id: str) -> dict[str, str]:
    return {MANAGED_LABEL: "true", RUN_ID_LABEL: run_id, TARGET_LABEL: target}


def resource_name(target: str, run_id: str) -> str:
    return f"restorecheck-{target}-{run_id[:12]}"


@dataclass(frozen=True)
class Placement:
    """Where the database container runs and how restorecheck reaches it."""

    access: Access
    port: int
    network: str | None = None
    volume: str | None = None


def container_spec(
    config: DockerRestore, *, target: str, run_id: str, password: SecretStr, placement: Placement
) -> dict[str, object]:
    """Keyword arguments for ``containers.run``; deliberately without ``ports``."""
    shared = isinstance(placement.access, SharedNamespace)
    spec: dict[str, object] = {
        "image": config.postgres_image,
        "name": resource_name(target, run_id),
        "detach": True,
        "labels": labels(target, run_id),
        "environment": {
            "POSTGRES_USER": SUPERUSER,
            "POSTGRES_PASSWORD": password.get_secret_value(),
            "POSTGRES_DB": config.database,
            "PGDATA": PGDATA,
            # The server listens on this port, and psql and pg_restore inside the container use it.
            "PGPORT": str(placement.port),
        },
        # Durability is pointless for a database that lives for one run; without it restores are
        # several times faster.
        "command": [
            "postgres",
            "-c",
            f"listen_addresses={'127.0.0.1' if shared else '*'}",
            "-c",
            "fsync=off",
            "-c",
            "synchronous_commit=off",
            "-c",
            "full_page_writes=off",
        ],
        "mem_limit": config.memory_limit,
        "nano_cpus": int(config.cpus * 1_000_000_000),
        "pids_limit": PIDS_LIMIT,
        "security_opt": ["no-new-privileges:true"],
        "cap_drop": ["ALL"],
        "cap_add": list(CAPABILITIES),
    }
    if config.tmpfs:
        spec["tmpfs"] = {DATA_DIR: "rw,nosuid,nodev,noexec"}
    else:
        spec["volumes"] = {placement.volume: {"bind": DATA_DIR, "mode": "rw"}}
    if isinstance(placement.access, SharedNamespace):
        spec["network_mode"] = f"container:{placement.access.container_id}"
    else:
        spec["network"] = placement.network
    return spec


def restore_command(backup_format: ResolvedFormat, *, database: str, no_owner: bool) -> list[str]:
    """The command that restores ``BACKUP_PATH`` inside the container, as the superuser.

    None of them stops at the first error: every problem is collected and classified.
    """
    if backup_format == "custom":
        command = ["pg_restore", "--no-password", "--dbname", database]
        if no_owner:
            command.append("--no-owner")
        return [*command, BACKUP_PATH]
    # Query results (e.g. set_config) go nowhere; errors arrive on stderr.
    psql = ["psql", "-X", "-q", "--no-password", "-o", "/dev/null", "--dbname", database]
    if backup_format == "plain":
        return [*psql, "-f", BACKUP_PATH]
    pipeline = f"gunzip -c {shlex.quote(BACKUP_PATH)} | {shlex.join(psql)}"
    # pipefail makes a broken gzip stream fail the command even if psql succeeds on what it got.
    return ["bash", "-o", "pipefail", "-c", pipeline]


def quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def role_statement(role: str) -> str:
    # Creating a role that exists (e.g. "postgres") is not an error worth stopping for.
    return (
        f"DO $$BEGIN CREATE ROLE {quote_identifier(role)} NOLOGIN; "
        "EXCEPTION WHEN duplicate_object THEN NULL; END$$;"
    )


def tar_stream(path: Path) -> Iterator[bytes]:
    """The backup as a tar archive holding ``restorecheck/backup``, produced while it is read.

    Streaming avoids a second copy of a possibly very large backup on disk.
    """
    size = path.stat().st_size
    directory = tarfile.TarInfo("restorecheck")
    directory.type = tarfile.DIRTYPE
    directory.mode = 0o755
    file = tarfile.TarInfo("restorecheck/backup")
    file.size = size
    file.mode = 0o644
    # PAX headers allow files above 8 GiB.
    yield directory.tobuf(format=tarfile.PAX_FORMAT)
    yield file.tobuf(format=tarfile.PAX_FORMAT)
    copied = 0
    with path.open("rb") as reader:
        while chunk := reader.read(CHUNK_SIZE):
            copied += len(chunk)
            yield chunk
    if copied != size:
        raise EngineError("the backup file changed while it was copied into the container")
    yield b"\0" * (-size % tarfile.BLOCKSIZE)
    yield b"\0" * (2 * tarfile.BLOCKSIZE)


class _Resources:
    """Everything created for one restore, removed in reverse order."""

    def __init__(self) -> None:
        self.container: Container | None = None
        self.network: Network | None = None
        self.volume: Volume | None = None

    def kill(self) -> None:
        if self.container is None:
            return
        try:
            self.container.kill()
        except (DockerException, RequestException) as exc:
            _log.warning(
                "could not stop the database container", id=self.container.id, error=str(exc)
            )

    def remove(self) -> None:
        if self.container is not None:
            _remove(
                "container", self.container.id, partial(self.container.remove, force=True, v=True)
            )
        if self.network is not None:
            _remove("network", self.network.id, self.network.remove)
        if self.volume is not None:
            _remove("volume", self.volume.id, partial(self.volume.remove, force=True))


def _remove(kind: str, object_id: str | None, remove: Callable[[], object]) -> None:
    try:
        remove()
    except NotFound:
        pass
    except (DockerException, RequestException) as exc:
        # Never raised: it would hide why the run ended. `restorecheck cleanup` removes leftovers.
        _log.error("could not remove a restore resource", kind=kind, id=object_id, error=str(exc))


class _Watchdog:
    """Stops the database container when the restore runs out of time."""

    def __init__(self, seconds: float, resources: _Resources) -> None:
        self.expired = threading.Event()
        self._resources = resources
        self._timer = threading.Timer(max(seconds, 0.0), self._expire)
        self._timer.daemon = True

    def _expire(self) -> None:
        self.expired.set()
        self._resources.kill()

    def __enter__(self) -> "_Watchdog":
        self._timer.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._timer.cancel()


@dataclass(frozen=True)
class _Job:
    """One restore in progress."""

    client: DockerClient
    backup: Path
    backup_format: ResolvedFormat
    target: str
    run_id: str
    access: Access
    resources: _Resources
    deadline: float


class DockerEngine:
    """Restores into a container started from ``restore.postgres_image``."""

    def __init__(
        self,
        config: DockerRestore,
        *,
        client_factory: ClientFactory = connect,
        access: Access | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._config = config
        self._client_factory = client_factory
        self._access = access
        self._clock = clock
        self._sleep = sleep

    @contextmanager
    def restore(
        self,
        backup: Path,
        *,
        backup_format: BackupFormat,
        target: str,
        run_id: str,
        timeout: timedelta | None = None,
    ) -> Iterator[RestoredDatabase]:
        resolved = resolve_format(backup, backup_format)
        # The caller passes what is left of restore.timeout after the download.
        timeout = min(timeout, self._config.timeout) if timeout else self._config.timeout
        started = self._clock()
        client = self._client_factory(timeout + API_TIMEOUT_MARGIN)
        resources = _Resources()
        log = _log.bind(target=target, run_id=run_id, image=self._config.postgres_image)
        try:
            job = _Job(
                client=client,
                backup=backup,
                backup_format=resolved,
                target=target,
                run_id=run_id,
                access=self._access or detect_access(client),
                resources=resources,
                deadline=started + timeout.total_seconds(),
            )
            with _Watchdog(timeout.total_seconds(), resources) as watchdog:
                try:
                    log.info("restore started", format=resolved)
                    try:
                        database = self._restore(job)
                    except (DockerException, RequestException, OSError) as exc:
                        if watchdog.expired.is_set():
                            raise self._timed_out() from exc
                        raise EngineError(
                            f"Docker failed during the restore ({type(exc).__name__})"
                        ) from exc
                    except (RestoreError, EngineError) as exc:
                        # A killed container makes the restore command fail: that is the timeout.
                        if watchdog.expired.is_set():
                            raise self._timed_out() from exc
                        raise
                    database = replace(
                        database, duration=timedelta(seconds=self._clock() - started)
                    )
                    log.info(
                        "restore finished",
                        duration=round(database.duration.total_seconds(), 1),
                        warnings=len(database.warnings),
                    )
                    # The caller's checks run here, still under the watchdog: the timeout covers
                    # the checks too. Their own errors pass through unchanged.
                    try:
                        yield database
                    except Exception as exc:
                        if watchdog.expired.is_set():
                            raise self._timed_out() from exc
                        raise
                    if watchdog.expired.is_set():
                        raise self._timed_out()
                finally:
                    resources.remove()
        finally:
            client.close()

    def _timed_out(self) -> RunTimeoutError:
        return RunTimeoutError(f"the restore did not finish within {self._config.timeout}")

    def _restore(self, job: _Job) -> RestoredDatabase:
        config = self._config
        self._ensure_image(job.client)
        self._check_deadline(job.deadline)
        placement = self._place(job)
        password = SecretStr(secrets.token_urlsafe(32))
        spec = container_spec(
            config, target=job.target, run_id=job.run_id, password=password, placement=placement
        )
        job.resources.container = job.client.containers.run(**spec)  # type: ignore[call-overload]
        container = job.resources.container
        self._wait_until_ready(container, job.deadline)
        host = self._host(container, placement)
        for role in config.roles:
            self._psql(container, role_statement(role))
        container.put_archive(ARCHIVE_ROOT, tar_stream(job.backup))
        self._check_deadline(job.deadline)

        command = restore_command(
            job.backup_format, database=config.database, no_owner=config.no_owner
        )
        exit_code, stderr = _run(container, command)
        self._check_container(container)
        result = classify(stderr, exit_code)
        if result.errors:
            raise RestoreError(f"the backup could not be restored: {result.summary()}")
        version = self._psql(container, "show server_version", tuples_only=True).strip()
        return RestoredDatabase(
            host=host,
            port=placement.port,
            database=config.database,
            user=SUPERUSER,
            password=password,
            server_version=version,
            format=job.backup_format,
            duration=timedelta(0),
            warnings=result.warnings,
        )

    def _place(self, job: _Job) -> Placement:
        name = resource_name(job.target, job.run_id)
        run_labels = labels(job.target, job.run_id)
        volume = None
        if not self._config.tmpfs:
            job.resources.volume = job.client.volumes.create(name=name, labels=run_labels)
            volume = name
        if isinstance(job.access, SharedNamespace):
            # Restores of other targets may share the namespace: each gets its own port.
            low, high = _SHARED_PORTS
            port = low + secrets.randbelow(high - low)
            return Placement(job.access, port, volume=volume)
        job.resources.network = job.client.networks.create(name, driver="bridge", labels=run_labels)
        return Placement(job.access, BRIDGE_PORT, network=name, volume=volume)

    def _ensure_image(self, client: DockerClient) -> None:
        image = self._config.postgres_image
        try:
            client.images.get(image)
        except ImageNotFound:
            _log.info("pulling image", image=image)
            try:
                client.images.pull(image)
            except DockerException as exc:
                raise EngineError(f"cannot pull image {image} ({type(exc).__name__})") from exc

    def _check_deadline(self, deadline: float) -> None:
        if self._clock() >= deadline:
            raise self._timed_out()

    def _wait_until_ready(self, container: Container, deadline: float) -> None:
        # TCP on 127.0.0.1, not the socket: during initdb the entrypoint runs a temporary server
        # that only listens on the socket, and it must not count as ready.
        while True:
            exit_code, _ = _run(container, ["pg_isready", "-q", "-h", "127.0.0.1"])
            if exit_code == 0:
                return
            self._check_container(container)
            self._check_deadline(deadline)
            self._sleep(POLL_INTERVAL)

    def _check_container(self, container: Container) -> None:
        container.reload()
        state = container.attrs.get("State", {})
        if state.get("OOMKilled"):
            raise EngineError(
                "the database container ran out of memory: raise restore.memory_limit "
                "(the tmpfs data directory counts against it) or set restore.tmpfs: false"
            )
        if container.status != "running":
            tail = container.logs(tail=LOG_TAIL).decode("utf-8", "replace").splitlines()
            raise EngineError(
                f"the database container stopped (exit code {state.get('ExitCode')}): "
                f"{summarise_log(tail)}"
            )

    def _host(self, container: Container, placement: Placement) -> str:
        if isinstance(placement.access, SharedNamespace):
            return "127.0.0.1"
        container.reload()
        networks = container.attrs.get("NetworkSettings", {}).get("Networks", {})
        address = str(networks.get(placement.network, {}).get("IPAddress", ""))
        if not address:
            raise EngineError("the database container has no address on its network")
        if placement.access.verify:
            try:
                with socket.create_connection((address, placement.port), REACHABILITY_TIMEOUT):
                    pass
            except OSError as exc:
                raise EngineError(
                    "the restored database is not reachable at its container address; run "
                    "restorecheck in a container with the Docker socket mounted"
                ) from exc
        return address

    def _psql(self, container: Container, sql: str, *, tuples_only: bool = False) -> str:
        command = ["psql", "-X", "--no-password", "-v", "ON_ERROR_STOP=1"]
        if tuples_only:
            command.append("-tA")
        command += ["--dbname", self._config.database, "-c", sql]
        exit_code, output = _run(container, command, stdout=True)
        if exit_code != 0:
            raise EngineError(
                f"preparing the database failed: {summarise_log(output.splitlines())}"
            )
        return output


def _run(container: Container, command: list[str], *, stdout: bool = False) -> tuple[int, str]:
    """Run ``command`` as the superuser; returns the exit code and stderr (or stdout and stderr)."""
    result = container.exec_run(command, user=SUPERUSER, demux=True)
    # With demux=True docker-py returns (stdout, stderr); the type stubs do not model that.
    output: object = result.output
    out, err = output if isinstance(output, tuple) else (output, None)
    text = _decode(err)
    if stdout:
        text = _decode(out) + text
    return int(result.exit_code or 0), text


def _decode(part: object) -> str:
    return part.decode("utf-8", "replace") if isinstance(part, bytes) else ""
