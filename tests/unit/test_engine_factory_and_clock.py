from datetime import UTC

from restorecheck.clock import SystemClock
from restorecheck.config import DockerRestore, ExternalRestore
from restorecheck.restore import DockerEngine, ExternalEngine, open_engine


def test_open_engine_builds_the_docker_engine() -> None:
    assert isinstance(open_engine(DockerRestore()), DockerEngine)


def test_open_engine_builds_the_external_engine() -> None:
    config = ExternalRestore.model_validate({"engine": "external", "dsn": "postgresql://db/x"})
    assert isinstance(open_engine(config), ExternalEngine)


def test_system_clock() -> None:
    clock = SystemClock()
    assert clock.now().tzinfo is UTC
    first = clock.monotonic()
    assert clock.monotonic() >= first
