"""Running targets in the background: a fixed number of workers and one run per target at a time.

A target that is queued or running is not queued again, so a slow restore never overlaps with the
next scheduled run of the same target. Restores are heavy, so ``serve.max_concurrent`` (default 1)
limits how many run at once; the others wait in the queue. Workers are daemon threads: a process
that has finished its graceful shutdown never waits for them.
"""

import queue
import threading
import uuid
from collections.abc import Callable
from enum import Enum

import structlog

from restorecheck.config import Target

_log = structlog.get_logger(__name__)

Job = Callable[[Target, str], None]
"""Verifies one target under the given run id."""


class Submission(Enum):
    QUEUED = "queued"
    BUSY = "busy"
    CLOSED = "closed"


def _new_run_id() -> str:
    return uuid.uuid4().hex


class Dispatcher:
    def __init__(
        self,
        job: Job,
        workers: int,
        *,
        on_finished: Callable[[], None] = lambda: None,
        new_run_id: Callable[[], str] = _new_run_id,
    ) -> None:
        self._job = job
        self._on_finished = on_finished
        self._new_run_id = new_run_id
        self._queue: queue.SimpleQueue[tuple[Target, str]] = queue.SimpleQueue()
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)
        self._pending: set[str] = set()
        self._active: dict[str, str] = {}
        self._closed = False
        for index in range(workers):
            threading.Thread(
                target=self._work, name=f"restorecheck-worker-{index}", daemon=True
            ).start()

    def submit(self, target: Target, reason: str) -> Submission:
        """Queue ``target`` unless it is queued or running already, or the dispatcher is closed."""
        with self._lock:
            if self._closed:
                return Submission.CLOSED
            if target.name in self._pending:
                return Submission.BUSY
            self._pending.add(target.name)
            self._queue.put((target, reason))
        _log.info("target queued", target=target.name, reason=reason)
        return Submission.QUEUED

    def idle(self) -> bool:
        with self._lock:
            return not self._pending

    def active_run_ids(self) -> list[str]:
        with self._lock:
            return list(self._active.values())

    def close(self) -> list[str]:
        """Accept nothing more and drop what has not started; returns the dropped targets."""
        dropped: list[str] = []
        with self._lock:
            self._closed = True
            while True:
                # A worker takes jobs without the lock, so the queue can empty under us.
                try:
                    target, _reason = self._queue.get_nowait()
                except queue.Empty:
                    break
                self._pending.discard(target.name)
                dropped.append(target.name)
            self._changed.notify_all()
        return dropped

    def wait_idle(self, timeout: float) -> bool:
        """Wait until nothing is queued or running; ``False`` if the timeout came first."""
        with self._changed:
            return self._changed.wait_for(lambda: not self._pending, timeout)

    def _work(self) -> None:
        while True:
            target, reason = self._queue.get()
            run_id = self._new_run_id()
            with self._lock:
                closed = self._closed
                if closed:
                    # Taken from the queue just before close() emptied it: it has not started.
                    self._pending.discard(target.name)
                    self._changed.notify_all()
                else:
                    self._active[target.name] = run_id
            if closed:
                self._on_finished()
                continue
            log = _log.bind(target=target.name, run_id=run_id)
            log.info("target started", reason=reason)
            try:
                self._job(target, run_id)
            except Exception:
                # The worker must survive to run the next target.
                log.exception("verifying the target failed unexpectedly")
            finally:
                with self._lock:
                    self._pending.discard(target.name)
                    self._active.pop(target.name, None)
                    self._changed.notify_all()
                self._on_finished()
