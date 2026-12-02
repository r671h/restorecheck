import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import respx
from prometheus_client.parser import text_string_to_metric_families
from typer.testing import CliRunner

from restorecheck.checks.results import RunResult
from restorecheck.cli import app
from restorecheck.config import RestorecheckConfig
from restorecheck.logging import LogFormat, LogLevel, configure_logging
from restorecheck.outputs import publish
from tests.unit.outputs.samples import RUN

TOKEN = "123456:telegram-secret-token"


def _config(tmp_path: Path, **sections: Any) -> RestorecheckConfig:
    return RestorecheckConfig.model_validate(
        {
            "version": 1,
            "targets": [
                {"name": "shop", "source": {"type": "local", "path": "/b", "pattern": "*"}}
            ],
            **sections,
        }
    )


@pytest.fixture
def log() -> io.StringIO:
    stream = io.StringIO()
    configure_logging(LogLevel.INFO, LogFormat.JSON, stream)
    return stream


@pytest.fixture
def telegram_down() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as router:
        router.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage").respond(500)
        yield router


def test_every_output_is_written(tmp_path: Path, telegram_down: respx.MockRouter) -> None:
    report = tmp_path / "out" / "last-report.json"
    textfile = tmp_path / "out" / "restorecheck.prom"
    config = _config(
        tmp_path,
        report={"json_path": str(report)},
        metrics={"textfile": str(textfile)},
        notifications={"telegram": {"bot_token": TOKEN, "chat_id": "1"}},
    )
    publish(config, RUN, sleep=lambda _seconds: None)
    assert json.loads(report.read_text(encoding="utf-8"))["run_id"] == RUN.run_id
    samples = {
        (sample.name, tuple(sorted(sample.labels.items()))): sample.value
        for family in text_string_to_metric_families(textfile.read_text(encoding="utf-8"))
        for sample in family.samples
    }
    # Notifications run before the export, so their failure is in the textfile.
    assert samples[("restorecheck_notification_errors_total", (("channel", "telegram"),))] == 1
    assert samples[("restorecheck_last_run_success", (("target", "shop"),))] == 1


def test_a_failing_output_does_not_stop_the_others(tmp_path: Path, log: io.StringIO) -> None:
    blocked = tmp_path / "blocked"
    blocked.mkdir()
    textfile = tmp_path / "restorecheck.prom"
    config = _config(
        tmp_path, report={"json_path": str(blocked)}, metrics={"textfile": str(textfile)}
    )
    publish(config, RUN)
    assert textfile.exists()
    events = [json.loads(line)["event"] for line in log.getvalue().splitlines()]
    assert "could not write the report" in events


def test_pushgateway_failure_is_logged_without_credentials(
    tmp_path: Path, log: io.StringIO
) -> None:
    config = _config(tmp_path, metrics={"pushgateway": "http://push:s3cret@127.0.0.1:1"})
    publish(config, RUN)
    text = log.getvalue()
    assert "could not push metrics to the Pushgateway" in text
    assert "s3cret" not in text


def test_run_command_publishes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    report = tmp_path / "last-report.json"
    config = tmp_path / "restorecheck.yaml"
    config.write_text(
        "version: 1\n"
        "targets:\n"
        "  - {name: shop, source: {type: local, path: /b, pattern: '*'}}\n"
        f"report: {{json_path: '{report.as_posix()}'}}\n",
        encoding="utf-8",
    )

    def fake_run(self: object, targets: object, *, fail_fast: bool = False) -> RunResult:
        return RUN

    monkeypatch.setattr("restorecheck.cli.Runner.run", fake_run)
    result = CliRunner().invoke(app, ["run", "-c", str(config), "-o", "json"])
    assert result.exit_code == 1  # billing failed; a failed check outranks an error
    assert json.loads(report.read_text(encoding="utf-8")) == json.loads(result.stdout)
