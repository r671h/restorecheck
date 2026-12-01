"""In-memory stand-ins for the parts of the Docker SDK the engine uses."""

import threading
from collections.abc import Callable, Iterable
from typing import Any

from docker.errors import DockerException, ImageNotFound, NotFound
from docker.models.containers import ExecResult

from restorecheck.restore.docker_engine import ARCHIVE_ROOT

# What an exec returns: exit code, stdout, stderr.
Reply = tuple[int, bytes, bytes]
Handler = Callable[[list[str]], Reply]


def default_handler(command: list[str]) -> Reply:
    if command[0] == "psql" and "show server_version" in command:
        return 0, b"17.12\n", b""
    return 0, b"", b""


class FakeContainer:
    def __init__(self, client: "FakeClient", spec: dict[str, Any]) -> None:
        self.client = client
        self.spec = spec
        self.id = "c0ffee"
        self.name = str(spec.get("name"))
        self.status = "running"
        self.attrs: dict[str, Any] = {
            "State": {"OOMKilled": False, "ExitCode": 0},
            "NetworkSettings": {
                "Networks": {str(spec.get("network")): {"IPAddress": "172.18.0.2"}}
            },
        }
        self.commands: list[list[str]] = []
        self.archive = b""
        self.removed = False
        self.killed = threading.Event()
        self.log_text = b"database system is ready to accept connections\n"

    def exec_run(self, command: list[str], *, user: str, demux: bool) -> ExecResult:
        assert user == "postgres"
        assert demux
        self.commands.append(command)
        code, out, err = self.client.handler(command)
        return ExecResult(code, (out or None, err or None))  # type: ignore[arg-type]

    def put_archive(self, path: str, data: Iterable[bytes]) -> bool:
        assert path == ARCHIVE_ROOT
        self.archive = b"".join(data)
        return True

    def reload(self) -> None:
        pass

    def logs(self, *, tail: int) -> bytes:
        return self.log_text

    def kill(self) -> None:
        self.status = "exited"
        self.killed.set()

    def remove(self, *, force: bool, v: bool) -> None:
        assert force
        assert v
        if self.client.fail_removal:
            raise DockerException("daemon went away")
        self.removed = True


class FakeNetwork:
    def __init__(self, name: str, labels: dict[str, str]) -> None:
        self.id = f"net-{name}"
        self.name = name
        self.labels = labels
        self.removed = False

    def remove(self) -> None:
        self.removed = True


class FakeVolume:
    def __init__(self, name: str, labels: dict[str, str]) -> None:
        self.id = name
        self.name = name
        self.labels = labels
        self.removed = False

    def remove(self, *, force: bool = False) -> None:
        self.removed = True


class _Containers:
    def __init__(self, client: "FakeClient") -> None:
        self.client = client
        self.created: list[FakeContainer] = []

    def run(self, **spec: Any) -> FakeContainer:
        if self.client.run_error is not None:
            raise self.client.run_error
        container = FakeContainer(self.client, spec)
        self.client.prepare(container)
        self.created.append(container)
        return container

    def get(self, container_id: str) -> object:
        if container_id in self.client.known_containers:
            return self.client.known_containers[container_id]
        raise NotFound("no such container")


class _Images:
    def __init__(self, client: "FakeClient") -> None:
        self.client = client
        self.pulled: list[str] = []

    def get(self, name: str) -> object:
        if not self.client.image_present:
            raise ImageNotFound("missing")
        return object()

    def pull(self, name: str) -> object:
        if self.client.pull_error is not None:
            raise self.client.pull_error
        self.pulled.append(name)
        return object()


class _Networks:
    def __init__(self) -> None:
        self.created: list[FakeNetwork] = []

    def create(self, name: str, *, driver: str, labels: dict[str, str]) -> FakeNetwork:
        assert driver == "bridge"
        network = FakeNetwork(name, labels)
        self.created.append(network)
        return network


class _Volumes:
    def __init__(self) -> None:
        self.created: list[FakeVolume] = []

    def create(self, *, name: str, labels: dict[str, str]) -> FakeVolume:
        volume = FakeVolume(name, labels)
        self.created.append(volume)
        return volume


class FakeClient:
    def __init__(self, handler: Handler = default_handler) -> None:
        self.handler = handler
        self.containers = _Containers(self)
        self.images = _Images(self)
        self.networks = _Networks()
        self.volumes = _Volumes()
        self.image_present = True
        self.pull_error: Exception | None = None
        self.run_error: Exception | None = None
        self.fail_removal = False
        self.known_containers: dict[str, Any] = {}
        self.info_result: dict[str, Any] = {
            "OperatingSystem": "Ubuntu 24.04",
            "SecurityOptions": [],
        }
        self.closed = False
        self.prepare: Callable[[FakeContainer], None] = lambda container: None

    def info(self) -> dict[str, Any]:
        return self.info_result

    def close(self) -> None:
        self.closed = True
