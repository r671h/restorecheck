"""The installed entry points work outside the test process."""

import shutil
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

EXPECTED_VERSION = f"restorecheck {version('restorecheck')}"


@pytest.fixture
def console_script() -> str:
    # The script sits next to the interpreter of the environment the tests run in, even when that
    # environment is not on PATH.
    script = shutil.which("restorecheck", path=str(Path(sys.executable).parent))
    assert script is not None, "the restorecheck console script is not installed"
    return script


def test_console_script_prints_version(console_script: str) -> None:
    result = subprocess.run(
        [console_script, "version"], capture_output=True, text=True, check=False, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == EXPECTED_VERSION


def test_python_module_prints_version() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "restorecheck", "version"],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == EXPECTED_VERSION


def test_console_script_reports_unimplemented_command(console_script: str) -> None:
    result = subprocess.run(
        [console_script, "serve"], capture_output=True, text=True, check=False, timeout=60
    )
    assert result.returncode == 2
    assert "serve: not implemented yet" in result.stderr
