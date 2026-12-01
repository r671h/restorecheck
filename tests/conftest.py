from collections.abc import Iterator

import pytest
import structlog


@pytest.fixture(autouse=True)
def _reset_structlog() -> Iterator[None]:
    """Restore structlog defaults so one test's logging setup cannot leak into the next."""
    yield
    structlog.reset_defaults()
