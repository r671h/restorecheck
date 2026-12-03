"""The installed entry points work outside the test process."""

import shutil
import signal
import socket
import subprocess
import sys
import time
from importlib.metadata import version
from pathlib import Path

import httpx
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


def test_serve_reports_a_missing_configuration(console_script: str, tmp_path: Path) -> None:
    missing = tmp_path / "absent.yaml"
    result = subprocess.run(
        [console_script, "serve", "--config", str(missing)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 2
    assert result.stderr == f"configuration file not found: {missing}\n"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


SERVE_CONFIG = """version: 1
metrics: {{listen: "127.0.0.1:{port}"}}
targets:
  - name: wiki
    schedule: "0 4 * * *"
    source: {{type: local, path: "{directory}", pattern: "*.sql"}}
    restore: {{engine: external, dsn: "postgresql://app:pw@127.0.0.1:1/wiki"}}
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot send SIGTERM to a process")
def test_serve_answers_over_http_and_stops_on_sigterm(console_script: str, tmp_path: Path) -> None:
    port = _free_port()
    config = tmp_path / "restorecheck.yaml"
    config.write_text(SERVE_CONFIG.format(port=port, directory=tmp_path), encoding="utf-8")
    base = f"http://127.0.0.1:{port}"
    process = subprocess.Popen(
        [console_script, "serve", "--config", str(config), "--log-format", "json"],
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                health = httpx.get(f"{base}/healthz", timeout=1)
                break
            except httpx.TransportError:
                assert process.poll() is None, "serve exited before answering"
                assert time.monotonic() < deadline, "serve did not answer within 30 s"
                # A real process starts in its own time; there is nothing to wait on but the port.
                time.sleep(0.1)
        assert health.status_code == 200
        # No target uses Docker, so serve is ready without it.
        assert httpx.get(f"{base}/readyz", timeout=5).status_code == 200
        assert "restorecheck_config_reload_success 1.0" in httpx.get(f"{base}/metrics").text
        process.send_signal(signal.SIGTERM)
        _stdout, stderr = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()
    assert process.returncode == 0, stderr
    assert '"event": "stopped"' in stderr
