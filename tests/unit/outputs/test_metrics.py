import threading
from collections.abc import Iterator
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest
from prometheus_client import generate_latest
from prometheus_client.parser import text_string_to_metric_families
from pydantic import SecretStr

from restorecheck import __version__
from restorecheck.checks.results import AssertionResult
from restorecheck.metrics import RunMetrics, push, write_textfile
from restorecheck.state import BackupSeen, Success, TargetState
from tests.unit.outputs.samples import ERROR, FAILED, PASSED, RUN

EXPECTED = {
    "restorecheck_last_run_timestamp_seconds": "gauge",
    "restorecheck_last_run_success": "gauge",
    "restorecheck_last_success_timestamp_seconds": "gauge",
    "restorecheck_last_run_status": "gauge",
    "restorecheck_backup_age_seconds": "gauge",
    "restorecheck_backup_size_bytes": "gauge",
    "restorecheck_restore_duration_seconds": "gauge",
    "restorecheck_run_duration_seconds": "histogram",
    "restorecheck_assertion_success": "gauge",
    "restorecheck_runs": "counter",
    "restorecheck_build_info": "gauge",
    "restorecheck_notification_errors": "counter",
}


def _families(text: str) -> dict[str, Any]:
    return {family.name: family for family in text_string_to_metric_families(text)}


def _value(metrics: RunMetrics, name: str, **labels: str) -> float | None:
    return metrics.registry.get_sample_value(name, labels)


@pytest.fixture
def metrics() -> RunMetrics:
    recorded = RunMetrics()
    for result in RUN.targets:
        recorded.record(result)
    recorded.notification_failed("slack")
    return recorded


def test_names_and_types_match_the_spec(metrics: RunMetrics) -> None:
    families = _families(generate_latest(metrics.registry).decode())
    assert {name: family.type for name, family in families.items()} == EXPECTED


def test_values_per_target(metrics: RunMetrics) -> None:
    assert _value(metrics, "restorecheck_last_run_success", target="shop") == 1
    assert _value(metrics, "restorecheck_last_run_success", target="billing") == 0
    assert _value(metrics, "restorecheck_last_run_timestamp_seconds", target="shop") == (
        PASSED.finished_at.timestamp()
    )
    assert _value(metrics, "restorecheck_last_success_timestamp_seconds", target="billing") == (
        FAILED.last_success_at.timestamp() if FAILED.last_success_at else None
    )
    assert _value(metrics, "restorecheck_last_success_timestamp_seconds", target="wiki") is None
    assert _value(metrics, "restorecheck_backup_age_seconds", target="shop") == 3 * 3600
    assert _value(metrics, "restorecheck_backup_size_bytes", target="shop") == 12 * 1024**2
    assert _value(metrics, "restorecheck_restore_duration_seconds", target="shop") == 41
    assert _value(metrics, "restorecheck_backup_size_bytes", target="wiki") is None
    assert _value(metrics, "restorecheck_run_duration_seconds_count", target="shop") == 1
    assert _value(metrics, "restorecheck_run_duration_seconds_sum", target="shop") == 55
    assert _value(metrics, "restorecheck_runs_total", target="wiki", result="error") == 1
    assert _value(metrics, "restorecheck_build_info", version=__version__) == 1
    assert _value(metrics, "restorecheck_notification_errors_total", channel="slack") == 1


@pytest.mark.parametrize(
    ("target", "status"), [("shop", "passed"), ("billing", "failed"), ("wiki", "error")]
)
def test_status_is_one_hot(metrics: RunMetrics, target: str, status: str) -> None:
    values = {
        s: _value(metrics, "restorecheck_last_run_status", target=target, status=s)
        for s in ("passed", "failed", "error")
    }
    assert values == {s: (1.0 if s == status else 0.0) for s in values}


def test_assertions_report_1_only_when_passed(metrics: RunMetrics) -> None:
    def check(name: str) -> float | None:
        return _value(metrics, "restorecheck_assertion_success", target="billing", assertion=name)

    assert check("backup_found") == 1
    assert check("max_backup_age") == 0
    assert check("sql.<no orphans>") == 0


def test_checks_removed_from_the_configuration_disappear() -> None:
    metrics = RunMetrics()
    metrics.record(PASSED)
    fewer = replace(PASSED, assertions=(AssertionResult("backup_found", "passed", "x", "y"),))
    metrics.record(fewer)
    text = generate_latest(metrics.registry).decode()
    assert "tables.orders.min_rows" not in text
    assert _value(metrics, "restorecheck_runs_total", target="shop", result="passed") == 2


def test_only_restorecheck_metrics(metrics: RunMetrics) -> None:
    names = {family.name for family in metrics.registry.collect()}
    assert all(name.startswith("restorecheck_") for name in names)


def test_textfile(metrics: RunMetrics, tmp_path: Path) -> None:
    path = tmp_path / "restorecheck.prom"
    write_textfile(metrics, path)
    families = _families(path.read_text(encoding="utf-8"))
    assert set(families) == set(EXPECTED)
    assert [p.name for p in tmp_path.iterdir()] == ["restorecheck.prom"]


# Pushgateway -------------------------------------------------------------------------------------


class _Gateway(BaseHTTPRequestHandler):
    received: ClassVar[list[dict[str, Any]]] = []

    def do_PUT(self) -> None:
        length = int(self.headers["Content-Length"])
        _Gateway.received.append(
            {
                "path": self.path,
                "authorization": self.headers.get("Authorization"),
                "body": self.rfile.read(length).decode(),
            }
        )
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture
def gateway() -> Iterator[str]:
    _Gateway.received = []
    server = HTTPServer(("127.0.0.1", 0), _Gateway)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_push_one_group_per_target(gateway: str) -> None:
    push(SecretStr(f"http://{gateway}"), [PASSED, ERROR])
    assert [request["path"] for request in _Gateway.received] == [
        "/metrics/job/restorecheck/target/shop",
        "/metrics/job/restorecheck/target/wiki",
    ]
    shop = _families(_Gateway.received[0]["body"])
    samples = shop["restorecheck_last_run_success"].samples
    assert [(sample.labels["target"], sample.value) for sample in samples] == [("shop", 1.0)]
    assert _Gateway.received[0]["authorization"] is None


def test_push_turns_url_credentials_into_basic_auth(gateway: str) -> None:
    push(SecretStr(f"http://push:s3cret@{gateway}"), [PASSED])
    # The Basic token is the base64 encoding of push and s3cret joined by a colon.
    assert _Gateway.received[0]["authorization"] == "Basic cHVzaDpzM2NyZXQ="


def test_push_failure_raises_oserror() -> None:
    with pytest.raises(OSError):  # noqa: PT011 - urllib raises several OSError subclasses
        push(SecretStr("http://127.0.0.1:1"), [PASSED])


def test_forget_drops_every_series_of_a_target() -> None:
    metrics = RunMetrics()
    metrics.record(PASSED)
    metrics.record(FAILED)
    metrics.forget("shop")
    metrics.forget("never-recorded")
    text = generate_latest(metrics.registry).decode()
    assert 'target="shop"' not in text
    assert 'target="billing"' in text
    # A later run of the same name starts from scratch.
    metrics.record(PASSED)
    assert (
        metrics.registry.get_sample_value(
            "restorecheck_runs_total", {"target": "shop", "result": "passed"}
        )
        == 1.0
    )


def test_concurrent_records_keep_every_target() -> None:
    metrics = RunMetrics()
    results = [replace(PASSED, target=f"t{number}") for number in range(16)]
    threads = [threading.Thread(target=metrics.record, args=(result,)) for result in results]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    for result in results:
        labels = {"target": result.target}
        assert metrics.registry.get_sample_value("restorecheck_last_run_success", labels) == 1.0


def test_seed_shows_the_last_run_known_from_the_state_file() -> None:
    metrics = RunMetrics()
    state = TargetState(
        last_status="failed",
        last_run_at=PASSED.finished_at,
        last_backup=BackupSeen(name="shop.dump", size=4096),
        last_success=Success(at=PASSED.started_at, backup_size=8192),
    )
    metrics.seed("shop", state)
    metrics.seed("wiki", TargetState(last_status="passed", last_run_at=PASSED.finished_at))
    value = metrics.registry.get_sample_value
    assert value("restorecheck_last_run_timestamp_seconds", {"target": "shop"}) == (
        PASSED.finished_at.timestamp()
    )
    assert value("restorecheck_last_run_success", {"target": "shop"}) == 0.0
    assert value("restorecheck_last_run_status", {"target": "shop", "status": "failed"}) == 1.0
    assert value("restorecheck_last_success_timestamp_seconds", {"target": "shop"}) == (
        PASSED.started_at.timestamp()
    )
    assert value("restorecheck_backup_size_bytes", {"target": "shop"}) == 4096.0
    # Nothing the state file does not hold: no durations, ages, checks or counted runs.
    assert value("restorecheck_backup_age_seconds", {"target": "shop"}) is None
    assert value("restorecheck_runs_total", {"target": "shop", "result": "failed"}) is None
    assert value("restorecheck_last_run_success", {"target": "wiki"}) == 1.0
    assert value("restorecheck_last_success_timestamp_seconds", {"target": "wiki"}) is None
    assert value("restorecheck_backup_size_bytes", {"target": "wiki"}) is None


def test_a_scrape_waits_until_a_result_is_recorded() -> None:
    metrics = RunMetrics()
    scraped = threading.Event()

    def scrape() -> None:
        generate_latest(metrics.registry)
        scraped.set()

    # Holding the lock stands for a result halfway recorded.
    with metrics._lock:
        thread = threading.Thread(target=scrape)
        thread.start()
        assert not scraped.wait(0.2)
    assert scraped.wait(10)
    thread.join()
