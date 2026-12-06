"""Daemon mode (SPEC §9): schedules, background runs, the HTTP endpoints, reload and shutdown.

The main thread runs the scheduling loop; workers verify targets; the HTTP server has threads of its
own. Signal handlers only set flags and wake the loop through a socket pair: a handler runs in the
main thread between two bytecodes, so taking a lock or writing a log line there can deadlock with
the code it interrupted.
"""

import select
import signal
import socket
import sys
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from types import FrameType
from typing import Final, Protocol
from zoneinfo import ZoneInfo

import structlog
from docker.errors import DockerException
from prometheus_client import Gauge
from requests.exceptions import RequestException

from restorecheck.checks.results import RunResult
from restorecheck.clock import Clock
from restorecheck.config import DockerRestore, RestorecheckConfig, Target, load_config
from restorecheck.errors import ConfigError, EngineError, InfrastructureError
from restorecheck.metrics import RunMetrics
from restorecheck.outputs import publish
from restorecheck.restore.cleanup import find_leftovers, remove_leftovers, remove_runs
from restorecheck.restore.docker_engine import ClientFactory, connect
from restorecheck.runner import Runner
from restorecheck.scheduler import MAX_WAIT, Scheduler
from restorecheck.serve.dispatcher import Dispatcher, Submission
from restorecheck.serve.server import Endpoints, make_server
from restorecheck.state import StateStore

_log = structlog.get_logger(__name__)

DOCKER_API_TIMEOUT: Final = timedelta(seconds=60)
READY_TIMEOUT: Final = timedelta(seconds=5)
# Probes come every few seconds; Docker is asked at most this often.
READY_CACHE_SECONDS: Final = 10.0
# Leftovers younger than the longest restore timeout plus this margin may belong to a `run` that is
# still going, so the clean-up on start leaves them alone.
CLEANUP_MARGIN: Final = timedelta(minutes=5)
# After the grace period the containers of unfinished restores are removed; this is how long their
# runs get to notice, record the error and clean up before the process exits anyway.
ABORT_WAIT: Final = timedelta(seconds=30)
# How often the HTTP server checks for a shutdown request; it delays only the final exit.
HTTP_POLL_INTERVAL: Final = 0.5

ConfigLoader = Callable[[Path, Mapping[str, str]], RestorecheckConfig]
Execute = Callable[[Target, str], RunResult]
"""Verifies one target under the given run id."""


class Wakeup(Protocol):
    def wait(self, timeout: float) -> None:
        """Return after ``timeout`` seconds or earlier, when `wake` was called."""
        ...

    def wake(self) -> None:
        """Safe to call from signal handlers and other threads."""
        ...


class SocketWakeup:
    """`Wakeup` over a socket pair: writing a byte needs no lock, so signal handlers can do it."""

    def __init__(self) -> None:
        self._reader, self._writer = socket.socketpair()
        self._reader.setblocking(False)
        self._writer.setblocking(False)

    def wake(self) -> None:
        try:
            self._writer.send(b"\0")
        except BlockingIOError:
            # The buffer is full of wake-ups not read yet; one more would change nothing.
            return

    def wait(self, timeout: float) -> None:
        select.select([self._reader], [], [], timeout)
        try:
            while self._reader.recv(256):
                continue
        except BlockingIOError:
            # Nothing left to read: every pending wake-up is consumed.
            return

    def close(self) -> None:
        self._reader.close()
        self._writer.close()


@dataclass(eq=False)
class Daemon:
    """``restorecheck serve``; build it with a validated configuration, then call `run`."""

    config: RestorecheckConfig
    config_path: Path
    environ: Mapping[str, str]
    tz: ZoneInfo
    clock: Clock
    state: StateStore
    wakeup: Wakeup
    load: ConfigLoader = load_config
    docker: ClientFactory = connect
    execute: Execute | None = None

    def __post_init__(self) -> None:
        self.metrics = RunMetrics()
        self._reload_success = Gauge(
            "restorecheck_config_reload_success",
            "1 if the last configuration reload of serve succeeded, else 0.",
            registry=self.metrics.registry,
        )
        self._reload_success.set(1)
        self._seed_metrics(self.config.targets)
        self._execute: Execute = self.execute or self._verify
        self.scheduler = Scheduler(self.config.targets, self.tz, self.clock.now())
        self.dispatcher = Dispatcher(
            self._job, self.config.serve.max_concurrent, on_finished=self.wakeup.wake
        )
        self.port: int | None = None
        # Runs whose containers the shutdown removed; written by the main thread before the
        # removal, read by workers once their restore fails.
        self._aborted: set[str] = set()
        # Written by signal handlers: plain assignments, read by the main loop.
        self._stop_requests = 0
        self._stop_reason = ""
        self._reload_requested = False
        self._stopping = False
        self._ready_lock = threading.Lock()
        self._ready_checked_at: float | None = None
        self._ready = (False, "starting")

    # Requests, safe from signal handlers ---------------------------------------------------------

    def request_stop(self, reason: str = "requested") -> None:
        """Stop after running restores finish; a second request stops waiting for them."""
        self._stop_reason = reason
        self._stop_requests += 1
        self.wakeup.wake()

    def request_reload(self) -> None:
        self._reload_requested = True
        self.wakeup.wake()

    # Lifecycle -----------------------------------------------------------------------------------

    def run(self) -> None:
        """Serve until a stop is requested; `InfrastructureError` if the address cannot be bound."""
        listen = self.config.metrics.listen
        endpoints = Endpoints(
            registry=self.metrics.registry,
            config=lambda: self.config,
            dispatcher=self.dispatcher,
            readiness=self.readiness,
        )
        try:
            server = make_server(listen, endpoints)
        except OSError as exc:
            reason = exc.strerror or type(exc).__name__
            raise InfrastructureError(f"cannot listen on {listen}: {reason}") from exc
        self.port = server.server_address[1]
        threading.Thread(
            target=server.serve_forever,
            args=(HTTP_POLL_INTERVAL,),
            name="restorecheck-http",
            daemon=True,
        ).start()
        _log.info("serving", listen=listen, port=self.port)
        try:
            self._remove_leftovers()
            self._log_schedule()
            self._loop()
        finally:
            self._shutdown()
            server.shutdown()
            server.server_close()
            _log.info("stopped")

    def readiness(self) -> tuple[bool, str]:
        """For ``/readyz``: not while shutting down, and Docker must answer if a target uses it."""
        if self._stopping:
            return False, "shutting down"
        if not _uses_docker(self.config):
            return True, "ready"
        with self._ready_lock:
            now = self.clock.monotonic()
            checked = self._ready_checked_at
            if checked is None or now - checked >= READY_CACHE_SECONDS:
                self._ready = self._docker_ready()
                self._ready_checked_at = now
            return self._ready

    def _loop(self) -> None:
        while not self._stop_requests:
            if self._reload_requested:
                self._reload_requested = False
                self._reload()
            for target in self.scheduler.due(self.clock.now()):
                if self.dispatcher.submit(target, reason="schedule") is Submission.BUSY:
                    _log.warning(
                        "skipping a scheduled run: the previous one is still queued or running",
                        target=target.name,
                    )
            self.wakeup.wait(self.scheduler.seconds_until_next(self.clock.now()))
        _log.info("stopping", reason=self._stop_reason)

    def _shutdown(self) -> None:
        self._stopping = True
        dropped = self.dispatcher.close()
        if dropped:
            _log.info("queued runs dropped", targets=dropped)
        if self._wait_idle(self.config.serve.shutdown_grace, interruptible=True):
            return
        run_ids = self.dispatcher.active_run_ids()
        _log.warning("removing the containers of unfinished restores", run_ids=run_ids)
        self._aborted.update(run_ids)
        self._remove_runs(run_ids)
        if not self._wait_idle(ABORT_WAIT, interruptible=False):
            _log.error("exiting with runs unfinished", run_ids=self.dispatcher.active_run_ids())

    def _wait_idle(self, limit: timedelta, *, interruptible: bool) -> bool:
        deadline = self.clock.monotonic() + limit.total_seconds()
        while not self.dispatcher.idle():
            if interruptible and self._stop_requests > 1:
                _log.warning("second stop request: not waiting for running restores")
                return False
            remaining = deadline - self.clock.monotonic()
            if remaining <= 0:
                return False
            self.wakeup.wait(min(remaining, MAX_WAIT.total_seconds()))
        return True

    # Runs ----------------------------------------------------------------------------------------

    def _job(self, target: Target, run_id: str) -> None:
        # Outputs follow the configuration of the moment the run started, even across a reload.
        config = self.config
        result = self._execute(target, run_id)
        if run_id in self._aborted:
            # Neither a passed nor a failed verification: nothing to record, export or notify.
            _log.warning("restore stopped by the shutdown, no result", target=target.name)
            return
        publish(config, result, metrics=self.metrics)

    def _verify(self, target: Target, run_id: str) -> RunResult:
        runner = Runner(
            clock=self.clock,
            state=self.state,
            new_run_id=lambda: run_id,
            cancelled=lambda: run_id in self._aborted,
        )
        return runner.run([target])

    # Reload --------------------------------------------------------------------------------------

    def _reload(self) -> None:
        _log.info("reloading the configuration", path=str(self.config_path))
        try:
            config = self.load(self.config_path, self.environ)
        except ConfigError as exc:
            self._reload_success.set(0)
            _log.error("configuration not reloaded, keeping the previous one", error=str(exc))
            return
        restart = _needs_restart(self.config, config)
        if restart:
            _log.warning("these settings change only after a restart", settings=restart)
        known = {t.name for t in self.config.targets}
        for name in known - {t.name for t in config.targets}:
            self.metrics.forget(name)
        self._seed_metrics([t for t in config.targets if t.name not in known])
        self.config = config
        self.scheduler.replace(config.targets, self.clock.now())
        self._reload_success.set(1)
        _log.info("configuration reloaded", targets=len(config.targets))
        self._log_schedule()

    def _seed_metrics(self, targets: Sequence[Target]) -> None:
        # Targets the state file knows report their last run before they run again.
        for target in targets:
            state = self.state.get(target.name)
            if state is not None:
                self.metrics.seed(target.name, state)

    def _log_schedule(self) -> None:
        next_runs = self.scheduler.next_runs()
        for target in self.config.targets:
            at = next_runs.get(target.name)
            if at is None:
                _log.info("target has no schedule; it runs only when triggered", target=target.name)
            else:
                _log.info(
                    "target scheduled",
                    target=target.name,
                    schedule=target.schedule,
                    next_run=at.astimezone(self.tz).isoformat(),
                )
        if not next_runs and not self.config.api.enable_trigger:
            _log.warning("no target has a schedule and the run trigger is off: nothing will run")

    # Docker --------------------------------------------------------------------------------------

    def _remove_leftovers(self) -> None:
        timeouts = [t.restore.timeout for t in self.config.targets if _is_docker(t)]
        if not timeouts:
            return
        older_than = max(timeouts) + CLEANUP_MARGIN
        try:
            client = self.docker(DOCKER_API_TIMEOUT)
            try:
                leftovers = find_leftovers(client, now=self.clock.now(), older_than=older_than)
                failures = remove_leftovers(client, leftovers)
            finally:
                client.close()
        except EngineError as exc:
            _log.error("could not clean up leftovers of earlier runs", error=str(exc))
            return
        if leftovers:
            _log.info(
                "cleaned up leftovers of earlier runs",
                found=[f"{item.kind} {item.name}" for item in leftovers],
                failed=failures,
            )

    def _remove_runs(self, run_ids: list[str]) -> None:
        if not run_ids:
            return
        try:
            client = self.docker(DOCKER_API_TIMEOUT)
            try:
                failures = remove_runs(client, run_ids)
            finally:
                client.close()
        except EngineError as exc:
            _log.error("could not remove the containers of unfinished restores", error=str(exc))
            return
        for failure in failures:
            _log.error("clean-up failed", detail=failure)

    def _docker_ready(self) -> tuple[bool, str]:
        try:
            client = self.docker(READY_TIMEOUT)
            try:
                client.ping()
            finally:
                client.close()
        except (EngineError, DockerException, RequestException) as exc:
            _log.warning("Docker is not reachable", error=type(exc).__name__)
            return False, "Docker is not reachable"
        return True, "ready"


class Controllable(Protocol):
    def request_stop(self, reason: str = ...) -> None: ...

    def request_reload(self) -> None: ...


@contextmanager
def signal_handlers(daemon: Controllable) -> Iterator[None]:
    """SIGTERM and SIGINT request a stop, SIGHUP (not on Windows) a reload; restored on exit."""

    def stop(signum: int, _frame: FrameType | None) -> None:
        daemon.request_stop(signal.Signals(signum).name)

    def reload(_signum: int, _frame: FrameType | None) -> None:
        daemon.request_reload()

    handlers: dict[signal.Signals, Callable[[int, FrameType | None], None]] = {
        signal.SIGTERM: stop,
        signal.SIGINT: stop,
    }
    if sys.platform != "win32":
        handlers[signal.SIGHUP] = reload
    previous = {number: signal.signal(number, handler) for number, handler in handlers.items()}
    try:
        yield
    finally:
        for number, handler in previous.items():
            if handler is not None:
                signal.signal(number, handler)


def _is_docker(target: Target) -> bool:
    return isinstance(target.restore, DockerRestore)


def _uses_docker(config: RestorecheckConfig) -> bool:
    return any(_is_docker(target) for target in config.targets)


def _needs_restart(old: RestorecheckConfig, new: RestorecheckConfig) -> list[str]:
    """Settings a reload reads but cannot apply to a running process."""
    changed: list[str] = []
    if old.serve.max_concurrent != new.serve.max_concurrent:
        changed.append("serve.max_concurrent")
    if old.metrics.listen != new.metrics.listen:
        changed.append("metrics.listen")
    if old.state != new.state:
        changed.append("state")
    return changed
