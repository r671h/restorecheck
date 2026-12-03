import threading
from collections.abc import Iterator

import pytest
from structlog.testing import capture_logs

from restorecheck.config import Target
from restorecheck.serve.dispatcher import Dispatcher, Submission
from tests.unit.serve.helpers import THREAD_TIMEOUT, target

SHOP = target("shop")
WIKI = target("wiki")


class Jobs:
    """A job that records each start and blocks until the test releases it."""

    def __init__(self) -> None:
        self.started: list[tuple[str, str]] = []
        self.release = threading.Event()
        self._started = threading.Condition()

    def __call__(self, job_target: Target, run_id: str) -> None:
        with self._started:
            self.started.append((job_target.name, run_id))
            self._started.notify_all()
        assert self.release.wait(THREAD_TIMEOUT)

    def wait_started(self, count: int) -> None:
        with self._started:
            assert self._started.wait_for(lambda: len(self.started) >= count, THREAD_TIMEOUT)


@pytest.fixture
def jobs() -> Iterator[Jobs]:
    jobs = Jobs()
    yield jobs
    # Workers never stay blocked after a test.
    jobs.release.set()


def ids() -> Iterator[str]:
    number = 0
    while True:
        number += 1
        yield f"run-{number}"


def make(jobs: Jobs, workers: int = 1) -> Dispatcher:
    run_ids = ids()
    return Dispatcher(jobs, workers, new_run_id=lambda: next(run_ids))


def test_a_queued_target_runs_with_a_new_run_id(jobs: Jobs) -> None:
    dispatcher = make(jobs)
    assert dispatcher.submit(SHOP, "test") is Submission.QUEUED
    jobs.wait_started(1)
    assert jobs.started == [("shop", "run-1")]
    assert dispatcher.active_run_ids() == ["run-1"]
    assert not dispatcher.idle()
    jobs.release.set()
    assert dispatcher.wait_idle(THREAD_TIMEOUT)
    assert dispatcher.active_run_ids() == []


def test_a_target_is_never_queued_twice(jobs: Jobs) -> None:
    dispatcher = make(jobs)
    dispatcher.submit(SHOP, "schedule")
    jobs.wait_started(1)
    assert dispatcher.submit(SHOP, "api") is Submission.BUSY
    jobs.release.set()
    assert dispatcher.wait_idle(THREAD_TIMEOUT)
    assert dispatcher.submit(SHOP, "api") is Submission.QUEUED
    assert dispatcher.wait_idle(THREAD_TIMEOUT)
    assert [name for name, _run_id in jobs.started] == ["shop", "shop"]


def test_max_concurrent_one_runs_targets_one_after_another(jobs: Jobs) -> None:
    dispatcher = make(jobs, workers=1)
    dispatcher.submit(SHOP, "schedule")
    jobs.wait_started(1)
    assert dispatcher.submit(WIKI, "schedule") is Submission.QUEUED
    # The only worker is busy with shop, so wiki waits in the queue.
    assert dispatcher.active_run_ids() == ["run-1"]
    assert dispatcher.submit(WIKI, "api") is Submission.BUSY
    jobs.release.set()
    assert dispatcher.wait_idle(THREAD_TIMEOUT)
    assert jobs.started == [("shop", "run-1"), ("wiki", "run-2")]


def test_more_workers_run_targets_at_the_same_time() -> None:
    both_running = threading.Barrier(2, timeout=THREAD_TIMEOUT)

    def job(_target: Target, _run_id: str) -> None:
        both_running.wait()

    dispatcher = Dispatcher(job, 2)
    dispatcher.submit(SHOP, "schedule")
    dispatcher.submit(WIKI, "schedule")
    # With one worker the barrier would time out and break.
    assert dispatcher.wait_idle(THREAD_TIMEOUT)
    assert not both_running.broken


def test_close_drops_queued_targets_and_refuses_new_ones(jobs: Jobs) -> None:
    dispatcher = make(jobs)
    dispatcher.submit(SHOP, "schedule")
    jobs.wait_started(1)
    dispatcher.submit(WIKI, "schedule")
    assert dispatcher.close() == ["wiki"]
    assert dispatcher.submit(WIKI, "api") is Submission.CLOSED
    # The running target is left to finish.
    assert dispatcher.active_run_ids() == ["run-1"]
    jobs.release.set()
    assert dispatcher.wait_idle(THREAD_TIMEOUT)
    assert jobs.started == [("shop", "run-1")]


def test_wait_idle_gives_up_after_its_timeout(jobs: Jobs) -> None:
    dispatcher = make(jobs)
    dispatcher.submit(SHOP, "schedule")
    jobs.wait_started(1)
    assert not dispatcher.wait_idle(0)


def test_a_failing_job_is_logged_and_the_worker_goes_on() -> None:
    finished = threading.Semaphore(0)
    ran: list[str] = []

    def job(job_target: Target, _run_id: str) -> None:
        ran.append(job_target.name)
        if job_target.name == "shop":
            raise RuntimeError("unexpected")

    dispatcher = Dispatcher(job, 1, on_finished=finished.release)
    with capture_logs() as logs:
        dispatcher.submit(SHOP, "schedule")
        assert finished.acquire(timeout=THREAD_TIMEOUT)
    dispatcher.submit(WIKI, "schedule")
    assert finished.acquire(timeout=THREAD_TIMEOUT)
    assert ran == ["shop", "wiki"]
    failure = next(log for log in logs if log["log_level"] == "error")
    assert failure["event"] == "verifying the target failed unexpectedly"
    assert failure["target"] == "shop"
    assert failure["exc_info"] is True
