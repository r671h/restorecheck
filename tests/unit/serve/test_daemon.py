import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from docker.errors import APIError
from structlog.testing import capture_logs

from restorecheck.checks.results import RunResult
from restorecheck.config import RestorecheckConfig, Target
from restorecheck.errors import InfrastructureError
from restorecheck.serve.daemon import Daemon, SocketWakeup, signal_handlers
from restorecheck.state import StateStore, TargetState
from tests.unit.serve.helpers import (
    T0,
    THREAD_TIMEOUT,
    FakeClock,
    FakeDocker,
    FakeWakeup,
    Item,
    make_config,
    run_result,
    with_listen,
)

DAILY = "0 4 * * *"
MANAGED = {"restorecheck.managed": "true"}

Build = Callable[..., Daemon]


class Runs:
    """A fake verification: records each run and returns once ``release`` is set."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.release = threading.Event()
        self.release.set()
        self._changed = threading.Condition()

    def __call__(self, run_target: Target, run_id: str) -> RunResult:
        with self._changed:
            self.calls.append((run_target.name, run_id))
            self._changed.notify_all()
        assert self.release.wait(THREAD_TIMEOUT)
        return run_result(run_target.name, run_id)

    def block(self) -> None:
        self.release.clear()

    def wait_started(self, count: int = 1) -> None:
        with self._changed:
            assert self._changed.wait_for(lambda: len(self.calls) >= count, THREAD_TIMEOUT)

    @property
    def names(self) -> list[str]:
        return [name for name, _run_id in self.calls]


@pytest.fixture(autouse=True)
def _quick_http_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("restorecheck.serve.daemon.HTTP_POLL_INTERVAL", 0.01)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def wakeup(clock: FakeClock) -> FakeWakeup:
    return FakeWakeup(clock)


@pytest.fixture
def runs() -> Iterator[Runs]:
    runs = Runs()
    yield runs
    # No worker stays blocked after a test.
    runs.release.set()


@pytest.fixture
def docker() -> FakeDocker:
    return FakeDocker()


@pytest.fixture
def build(
    tmp_path: Path, clock: FakeClock, wakeup: FakeWakeup, runs: Runs, docker: FakeDocker
) -> Build:
    def build(config: RestorecheckConfig, **overrides: Any) -> Daemon:
        settings: dict[str, Any] = {
            "config": config,
            "config_path": tmp_path / "restorecheck.yaml",
            "environ": {},
            "tz": ZoneInfo("UTC"),
            "clock": clock,
            "state": StateStore.disabled(),
            "wakeup": wakeup,
            "docker": docker,
            "execute": runs,
            **overrides,
        }
        return Daemon(**settings)

    return build


def stop_on_wait(daemon: Daemon, wakeup: FakeWakeup, count: int = 1) -> None:
    def script(number: int) -> None:
        if number == count:
            assert daemon.dispatcher.wait_idle(THREAD_TIMEOUT)
            daemon.request_stop()

    wakeup.on_wait = script


def sample(daemon: Daemon, name: str, **labels: str) -> float | None:
    return daemon.metrics.registry.get_sample_value(name, labels)


# Scheduling --------------------------------------------------------------------------------------


def test_a_target_runs_when_its_schedule_comes(
    build: Build, wakeup: FakeWakeup, runs: Runs
) -> None:
    daemon = build(make_config({"name": "shop", "schedule": DAILY}, {"name": "wiki"}))
    stop_on_wait(daemon, wakeup, count=2)
    with capture_logs() as logs:
        daemon.run()
    # The clock starts at 03:59:30.
    assert wakeup.waits[0] == 30.0
    assert runs.names == ["shop"]
    assert len(runs.calls[0][1]) == 32
    assert sample(daemon, "restorecheck_last_run_success", target="shop") == 1.0
    scheduled = next(log for log in logs if log["event"] == "target scheduled")
    assert scheduled["next_run"] == "2026-12-02T04:00:00+00:00"
    assert any(
        log["event"] == "target has no schedule; it runs only when triggered" for log in logs
    )


def test_next_runs_are_logged_in_the_schedule_time_zone(build: Build, wakeup: FakeWakeup) -> None:
    daemon = build(make_config({"name": "shop", "schedule": DAILY}), tz=ZoneInfo("Europe/Berlin"))
    stop_on_wait(daemon, wakeup)
    with capture_logs() as logs:
        daemon.run()
    scheduled = next(log for log in logs if log["event"] == "target scheduled")
    assert scheduled["next_run"] == "2026-12-03T04:00:00+01:00"


def test_a_scheduled_run_is_skipped_while_the_previous_one_runs(
    build: Build, wakeup: FakeWakeup, runs: Runs
) -> None:
    runs.block()
    daemon = build(make_config({"name": "shop", "schedule": "* * * * *"}))

    def script(number: int) -> None:
        if number == 2:
            runs.wait_started()
        if number == 3:
            runs.release.set()
            assert daemon.dispatcher.wait_idle(THREAD_TIMEOUT)
            daemon.request_stop()

    wakeup.on_wait = script
    with capture_logs() as logs:
        daemon.run()
    assert runs.names == ["shop"]
    skipped = [log for log in logs if log["event"].startswith("skipping a scheduled run")]
    assert [log["target"] for log in skipped] == ["shop"]


def test_nothing_to_run_is_a_warning(build: Build, wakeup: FakeWakeup) -> None:
    daemon = build(make_config({"name": "wiki"}))
    stop_on_wait(daemon, wakeup)
    with capture_logs() as logs:
        daemon.run()
    assert any(log["event"].startswith("no target has a schedule") for log in logs)


def test_the_default_verification_runs_the_runner(
    build: Build, wakeup: FakeWakeup, tmp_path: Path
) -> None:
    source = {"type": "local", "path": str(tmp_path), "pattern": "*.dump"}
    config = make_config({"name": "shop", "schedule": DAILY, "source": source})
    daemon = build(config, execute=None)
    stop_on_wait(daemon, wakeup, count=2)
    daemon.run()
    # The directory holds no backup: the run happened and failed, without touching Docker.
    assert sample(daemon, "restorecheck_last_run_status", target="shop", status="failed") == 1.0


# Reload ------------------------------------------------------------------------------------------

NEW_CONFIG = """\
version: 1
serve: {max_concurrent: 2}
targets:
  - name: shop
    schedule: "0 4 * * *"
    source: {type: local, path: /backups, pattern: "*.dump"}
  - name: wiki
    schedule: "0 5 * * *"
    source: {type: local, path: /backups, pattern: "*.sql"}
"""


def test_a_reload_applies_a_valid_configuration(
    build: Build, wakeup: FakeWakeup, tmp_path: Path
) -> None:
    old = make_config(
        {"name": "shop", "schedule": DAILY}, {"name": "retired", "schedule": "0 6 * * *"}
    )
    daemon = build(old)
    daemon.metrics.record(run_result("retired", "r-1").targets[0])
    (tmp_path / "restorecheck.yaml").write_text(NEW_CONFIG, encoding="utf-8")
    daemon.request_reload()
    stop_on_wait(daemon, wakeup)
    with capture_logs() as logs:
        daemon.run()
    assert [t.name for t in daemon.config.targets] == ["shop", "wiki"]
    assert daemon.scheduler.next_runs() == {
        "shop": T0 + timedelta(seconds=30),
        "wiki": T0 + timedelta(hours=1, seconds=30),
    }
    assert sample(daemon, "restorecheck_config_reload_success") == 1.0
    # Series of a removed target disappear instead of alerting for ever.
    assert sample(daemon, "restorecheck_last_run_success", target="retired") is None
    restart = next(log for log in logs if log["event"].startswith("these settings change only"))
    assert restart["settings"] == ["serve.max_concurrent", "metrics.listen"]


@pytest.mark.parametrize("content", ["version: 1\ntargets: []\n", None])
def test_an_invalid_reload_keeps_the_previous_configuration(
    build: Build, wakeup: FakeWakeup, tmp_path: Path, content: str | None
) -> None:
    config = make_config({"name": "shop", "schedule": DAILY})
    daemon = build(config)
    if content is not None:
        (tmp_path / "restorecheck.yaml").write_text(content, encoding="utf-8")
    daemon.request_reload()
    stop_on_wait(daemon, wakeup)
    with capture_logs() as logs:
        daemon.run()
    assert daemon.config is config
    assert sample(daemon, "restorecheck_config_reload_success") == 0.0
    failure = next(log for log in logs if log["log_level"] == "error")
    assert failure["event"] == "configuration not reloaded, keeping the previous one"


def test_metrics_start_from_the_state_file(build: Build, wakeup: FakeWakeup) -> None:
    known = {
        "shop": TargetState(last_status="passed", last_run_at=T0 - timedelta(hours=20)),
        "retired": TargetState(last_status="failed", last_run_at=T0 - timedelta(days=9)),
    }
    daemon = build(make_config({"name": "shop"}), state=StateStore(None, known))
    expected = (T0 - timedelta(hours=20)).timestamp()
    assert sample(daemon, "restorecheck_last_run_timestamp_seconds", target="shop") == expected
    assert sample(daemon, "restorecheck_last_run_success", target="shop") == 1.0
    # Only configured targets are exported.
    assert sample(daemon, "restorecheck_last_run_success", target="retired") is None


def test_a_reload_fills_the_metrics_of_added_targets(
    build: Build, wakeup: FakeWakeup, tmp_path: Path
) -> None:
    known = {"wiki": TargetState(last_status="failed", last_run_at=T0 - timedelta(hours=3))}
    daemon = build(make_config({"name": "shop"}), state=StateStore(None, known))
    assert sample(daemon, "restorecheck_last_run_success", target="wiki") is None
    (tmp_path / "restorecheck.yaml").write_text(NEW_CONFIG, encoding="utf-8")
    daemon.request_reload()
    stop_on_wait(daemon, wakeup)
    daemon.run()
    assert sample(daemon, "restorecheck_last_run_success", target="wiki") == 0.0


# Shutdown ----------------------------------------------------------------------------------------


def start_blocked_run(daemon: Daemon, runs: Runs, *names: str) -> None:
    runs.block()
    for target in daemon.config.targets:
        if target.name in names:
            daemon.dispatcher.submit(target, "test")
    runs.wait_started()


def test_shutdown_waits_for_running_restores(
    build: Build, wakeup: FakeWakeup, runs: Runs, docker: FakeDocker
) -> None:
    daemon = build(make_config({"name": "shop"}))
    start_blocked_run(daemon, runs, "shop")

    def script(number: int) -> None:
        if number == 1:
            daemon.request_stop("SIGTERM")
            runs.release.set()
            assert daemon.dispatcher.wait_idle(THREAD_TIMEOUT)

    wakeup.on_wait = script
    with capture_logs() as logs:
        daemon.run()
    assert wakeup.waits == [60.0]
    assert not any("restorecheck.run_id" in str(f) for f in docker.filters)
    assert {"event": "stopping", "log_level": "info", "reason": "SIGTERM"} in logs
    assert daemon.readiness() == (False, "shutting down")


def test_restores_running_after_the_grace_period_are_removed(
    build: Build, wakeup: FakeWakeup, runs: Runs, docker: FakeDocker
) -> None:
    daemon = build(make_config({"name": "shop"}, serve={"shutdown_grace": "2m"}))
    start_blocked_run(daemon, runs, "shop")
    run_id = runs.calls[0][1]
    running = Item("container", "restorecheck-shop", T0, {**MANAGED, "restorecheck.run_id": run_id})
    other = Item("container", "restorecheck-wiki", T0, {**MANAGED, "restorecheck.run_id": "other"})
    docker.items += [running, other]
    wakeup.on_wait = lambda number: daemon.request_stop() if number == 1 else None
    with capture_logs() as logs:
        daemon.run()
    # The grace period in waits of at most a minute, then up to 30 s for the runs to end.
    assert wakeup.waits == [60.0, 60.0, 60.0, 30.0]
    assert (running.removed, other.removed) == (True, False)
    assert any(log["event"] == "exiting with runs unfinished" for log in logs)
    # When the stopped run returns, its result is neither exported nor sent.
    with capture_logs() as late:
        runs.release.set()
        assert daemon.dispatcher.wait_idle(THREAD_TIMEOUT)
    assert sample(daemon, "restorecheck_last_run_success", target="shop") is None
    assert [log["event"] for log in late if log["log_level"] == "warning"] == [
        "restore stopped by the shutdown, no result"
    ]


def test_a_second_stop_request_does_not_wait_for_the_grace_period(
    build: Build, wakeup: FakeWakeup, runs: Runs, docker: FakeDocker
) -> None:
    daemon = build(make_config({"name": "shop"}))
    start_blocked_run(daemon, runs, "shop")

    def script(number: int) -> None:
        if number == 1:
            daemon.request_stop("SIGINT")
            daemon.request_stop("SIGINT")

    wakeup.on_wait = script
    with capture_logs() as logs:
        daemon.run()
    assert wakeup.waits == [60.0, 30.0]
    assert any(log["event"].startswith("second stop request") for log in logs)
    assert any(f"restorecheck.run_id={runs.calls[0][1]}" in str(f) for f in docker.filters)


def test_queued_runs_are_dropped_on_shutdown(build: Build, wakeup: FakeWakeup, runs: Runs) -> None:
    daemon = build(make_config({"name": "shop"}, {"name": "wiki"}))
    # One worker: shop runs, wiki waits in the queue.
    start_blocked_run(daemon, runs, "shop", "wiki")
    wakeup.on_wait = lambda number: daemon.request_stop() if number == 1 else None
    with capture_logs() as logs:
        daemon.run()
    dropped = next(log for log in logs if log["event"] == "queued runs dropped")
    assert dropped["targets"] == ["wiki"]
    runs.release.set()
    assert daemon.dispatcher.wait_idle(THREAD_TIMEOUT)
    assert runs.names == ["shop"]


def test_unreachable_docker_during_shutdown_is_logged(
    build: Build, wakeup: FakeWakeup, runs: Runs
) -> None:
    daemon = build(make_config({"name": "shop"}), docker=FakeDocker(reachable=False))
    start_blocked_run(daemon, runs, "shop")
    wakeup.on_wait = lambda number: daemon.request_stop() if number == 1 else None
    with capture_logs() as logs:
        daemon.run()
    events = [log["event"] for log in logs if log["log_level"] == "error"]
    assert "could not remove the containers of unfinished restores" in events


# Start-up ----------------------------------------------------------------------------------------


def test_leftovers_older_than_the_longest_restore_are_removed_on_start(
    build: Build, wakeup: FakeWakeup, docker: FakeDocker
) -> None:
    # The longest restore timeout is 1h: with the margin, only what is older than 65 minutes goes.
    old = Item("container", "restorecheck-shop-old", T0 - timedelta(minutes=66), MANAGED)
    recent = Item("volume", "restorecheck-shop-new", T0 - timedelta(minutes=64), MANAGED)
    docker.items += [old, recent]
    config = make_config(
        {"name": "shop", "restore": {"timeout": "1h"}}, {"name": "wiki", "restore": {}}
    )
    daemon = build(config)
    stop_on_wait(daemon, wakeup)
    with capture_logs() as logs:
        daemon.run()
    assert (old.removed, recent.removed) == (True, False)
    cleaned = next(log for log in logs if log["event"] == "cleaned up leftovers of earlier runs")
    assert cleaned["found"] == ["container restorecheck-shop-old"]


def test_unreachable_docker_on_start_is_logged_and_serve_goes_on(
    build: Build, wakeup: FakeWakeup, runs: Runs
) -> None:
    daemon = build(
        make_config({"name": "shop", "schedule": DAILY}), docker=FakeDocker(reachable=False)
    )
    stop_on_wait(daemon, wakeup, count=2)
    with capture_logs() as logs:
        daemon.run()
    assert any(log["event"] == "could not clean up leftovers of earlier runs" for log in logs)
    assert runs.names == ["shop"]


def test_targets_without_docker_never_touch_docker(
    build: Build, wakeup: FakeWakeup, docker: FakeDocker
) -> None:
    external = {"engine": "external", "dsn": "postgresql://app:pw@db/app"}
    daemon = build(make_config({"name": "wiki", "restore": external}))
    stop_on_wait(daemon, wakeup)
    daemon.run()
    assert docker.timeouts == []


def test_an_address_that_cannot_be_bound_is_an_infrastructure_error(build: Build) -> None:
    # 192.0.2.0/24 is reserved for documentation and assigned to no local interface.
    daemon = build(with_listen(make_config({"name": "shop"}), "192.0.2.1:9187"))
    with pytest.raises(InfrastructureError, match=r"cannot listen on 192\.0\.2\.1:9187"):
        daemon.run()


# Readiness and HTTP ------------------------------------------------------------------------------


def test_readiness_asks_docker_at_most_every_ten_seconds(
    build: Build, clock: FakeClock, docker: FakeDocker
) -> None:
    daemon = build(make_config({"name": "shop"}))
    assert daemon.readiness() == (True, "ready")
    clock.advance(9)
    assert daemon.readiness() == (True, "ready")
    assert docker.pings == 1
    docker.ping_error = APIError("daemon is restarting")
    clock.advance(1)
    assert daemon.readiness() == (False, "Docker is not reachable")
    assert docker.pings == 2
    assert docker.timeouts == [timedelta(seconds=5)] * 2


def test_readiness_without_docker_targets_needs_no_docker(build: Build, docker: FakeDocker) -> None:
    external = {"engine": "external", "dsn": "postgresql://app:pw@db/app"}
    daemon = build(make_config({"name": "wiki", "restore": external}))
    assert daemon.readiness() == (True, "ready")
    assert docker.timeouts == []


def test_unreachable_docker_makes_serve_unready(build: Build) -> None:
    daemon = build(make_config({"name": "shop"}), docker=FakeDocker(reachable=False))
    assert daemon.readiness() == (False, "Docker is not reachable")


def test_the_endpoints_are_served_while_the_daemon_runs(build: Build, wakeup: FakeWakeup) -> None:
    daemon = build(make_config({"name": "shop"}))
    answers: dict[str, httpx.Response] = {}

    def script(number: int) -> None:
        if number == 1:
            with httpx.Client(base_url=f"http://127.0.0.1:{daemon.port}") as client:
                answers["metrics"] = client.get("/metrics")
                answers["readyz"] = client.get("/readyz")
            daemon.request_stop()

    wakeup.on_wait = script
    daemon.run()
    assert "restorecheck_config_reload_success 1.0" in answers["metrics"].text
    assert answers["readyz"].status_code == 200


# Wake-ups and signals ----------------------------------------------------------------------------


def test_a_wake_up_from_another_thread_ends_the_wait() -> None:
    wakeup = SocketWakeup()
    try:
        threading.Thread(target=wakeup.wake).start()
        started = time.monotonic()
        wakeup.wait(THREAD_TIMEOUT)
        assert time.monotonic() - started < THREAD_TIMEOUT
    finally:
        wakeup.close()


def test_one_wait_consumes_every_pending_wake_up() -> None:
    wakeup = SocketWakeup()
    try:
        for _ in range(3):
            wakeup.wake()
        wakeup.wait(0)
        started = time.monotonic()
        wakeup.wait(0.05)
        assert time.monotonic() - started >= 0.04
    finally:
        wakeup.close()


def test_a_full_wake_up_buffer_is_not_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class Full:
        def send(self, data: bytes) -> int:
            raise BlockingIOError

    wakeup = SocketWakeup()
    try:
        monkeypatch.setattr(wakeup, "_writer", Full())
        wakeup.wake()
    finally:
        monkeypatch.undo()
        wakeup.close()


class Recorder:
    def __init__(self) -> None:
        self.stops: list[str] = []
        self.reloads = 0

    def request_stop(self, reason: str = "requested") -> None:
        self.stops.append(reason)

    def request_reload(self) -> None:
        self.reloads += 1


def test_sigterm_and_sigint_request_a_stop_until_the_handlers_are_restored() -> None:
    before = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGINT)}
    recorder = Recorder()
    with signal_handlers(recorder):
        signal.raise_signal(signal.SIGTERM)
        signal.raise_signal(signal.SIGINT)
    assert recorder.stops == ["SIGTERM", "SIGINT"]
    assert {number: signal.getsignal(number) for number in before} == before


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no SIGHUP")
def test_sighup_requests_a_reload() -> None:
    recorder = Recorder()
    with signal_handlers(recorder):
        # By name: the attribute does not exist where the type checker may run (Windows).
        signal.raise_signal(signal.Signals["SIGHUP"])
    assert (recorder.reloads, recorder.stops) == (1, [])
