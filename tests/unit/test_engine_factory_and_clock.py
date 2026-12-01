from datetime import UTC

import pytest

from restorecheck.clock import SystemClock
from restorecheck.config import DockerRestore, ExternalRestore
from restorecheck.errors import EngineError
from restorecheck.restore import DockerEngine, open_engine


def test_open_engine_builds_the_docker_engine() -> None:
    assert isinstance(open_engine(DockerRestore()), DockerEngine)


def test_external_engine_is_not_available_yet() -> None:
    config = ExternalRestore.model_validate({"engine": "external", "dsn": "postgresql://db/x"})
    with pytest.raises(EngineError, match="not available yet"):
        open_engine(config)


def test_system_clock() -> None:
    clock = SystemClock()
    assert clock.now().tzinfo is UTC
    first = clock.monotonic()
    assert clock.monotonic() >= first
