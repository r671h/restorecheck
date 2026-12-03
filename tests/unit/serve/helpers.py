"""Fakes shared by the serve tests: time, wake-ups, Docker and run results."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from docker import DockerClient

from restorecheck.checks.results import RunResult, Status, TargetResult
from restorecheck.config import RestorecheckConfig, Target
from restorecheck.errors import EngineError

T0 = datetime(2026, 12, 2, 3, 59, 30, tzinfo=UTC)
# Long enough for a worker thread to finish a trivial job on a slow CI machine.
THREAD_TIMEOUT = 10.0


def make_config(*targets: dict[str, Any], **sections: Any) -> RestorecheckConfig:
    """A configuration with local-source targets; ``metrics.listen`` binds a free local port."""
    config = RestorecheckConfig.model_validate(
        {
            "version": 1,
            "targets": [
                {"source": {"type": "local", "path": "/backups", "pattern": "*.dump"}, **target}
                for target in targets
            ],
            **sections,
        }
    )
    # Port 0 is no valid setting, but tests need the operating system to pick a free port.
    return with_listen(config, "127.0.0.1:0")


def with_listen(config: RestorecheckConfig, listen: str) -> RestorecheckConfig:
    metrics = config.metrics.model_copy(update={"listen": listen})
    return config.model_copy(update={"metrics": metrics})


def target(name: str, schedule: str | None = None, **settings: Any) -> Target:
    spec: dict[str, Any] = {"name": name, **settings}
    if schedule is not None:
        spec["schedule"] = schedule
    return make_config(spec).targets[0]


def run_result(name: str, run_id: str, status: Status = "passed") -> RunResult:
    result = TargetResult(
        target=name,
        status=status,
        started_at=T0,
        finished_at=T0 + timedelta(seconds=5),
    )
    return RunResult(run_id, T0, T0 + timedelta(seconds=5), (result,))


class FakeClock:
    def __init__(self, start: datetime = T0) -> None:
        self.start = start
        self.seconds = 0.0

    def now(self) -> datetime:
        return self.start + timedelta(seconds=self.seconds)

    def monotonic(self) -> float:
        return self.seconds

    def advance(self, seconds: float) -> None:
        self.seconds += seconds


class FakeWakeup:
    """Waiting moves the fake clock forward at once; ``on_wait`` scripts what happens meanwhile."""

    LIMIT = 1000

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.waits: list[float] = []
        self.wakes = 0
        self.on_wait: Callable[[int], None] = lambda count: None

    def wait(self, timeout: float) -> None:
        self.waits.append(timeout)
        # A test whose script never stops the daemon fails instead of spinning for ever.
        assert len(self.waits) < self.LIMIT, "the daemon never stopped"
        self.clock.advance(timeout)
        self.on_wait(len(self.waits))

    def wake(self) -> None:
        self.wakes += 1


@dataclass
class Item:
    """A container, network or volume; ``labels`` drive the label filters of the fake."""

    kind: str
    name: str
    created: datetime
    labels: dict[str, str] = field(default_factory=dict)
    removed: bool = False

    @property
    def id(self) -> str:
        return f"id-{self.name}"

    @property
    def attrs(self) -> dict[str, str]:
        return {"Created": self.created.isoformat(), "CreatedAt": self.created.isoformat()}

    def remove(self, **_options: object) -> None:
        self.removed = True


class _Collection:
    def __init__(self, docker: "FakeDocker", kind: str) -> None:
        self._docker = docker
        self._kind = kind

    def list(self, **options: Any) -> list[Item]:
        filters = options.get("filters") or {}
        self._docker.filters.append(filters)
        wanted = filters.get("label", [])
        wanted = [wanted] if isinstance(wanted, str) else wanted
        return [
            item
            for item in self._docker.items
            if item.kind == self._kind
            and not item.removed
            and set(wanted) <= {f"{key}={value}" for key, value in item.labels.items()}
        ]

    def get(self, name: str) -> Item:
        return next(i for i in self._docker.items if i.kind == self._kind and i.name == name)


class FakeDocker:
    """A Docker client factory and the client it returns, in one object."""

    def __init__(
        self,
        items: Sequence[Item] = (),
        *,
        reachable: bool = True,
        ping_error: Exception | None = None,
    ) -> None:
        self.items = list(items)
        self.reachable = reachable
        self.ping_error = ping_error
        self.timeouts: list[timedelta] = []
        self.filters: list[dict[str, Any]] = []
        self.pings = 0
        self.closed = 0
        self.containers = _Collection(self, "container")
        self.networks = _Collection(self, "network")
        self.volumes = _Collection(self, "volume")

    def __call__(self, timeout: timedelta) -> DockerClient:
        self.timeouts.append(timeout)
        if not self.reachable:
            raise EngineError("Docker is not reachable (DockerException)")
        return cast("DockerClient", self)

    def ping(self) -> bool:
        self.pings += 1
        if self.ping_error is not None:
            raise self.ping_error
        return True

    def close(self) -> None:
        self.closed += 1
