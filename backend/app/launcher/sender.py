"""One dedicated background sender per brain process (M6 audit of 3314c59, item 2).

`/auth/email/start` must never hold a request worker thread while mail is sent: an SMTP server that hangs
or refuses would otherwise hold a FastAPI threadpool thread per start for every connect timeout and retry
pause, and enough starts would leave nothing to serve /launcher/me. So the route only *submits* a job here
and returns. A single daemon thread runs the jobs one at a time. A retry is not a sleep: the job is put back
with a due time and the thread works on other jobs (or waits) until then.

The queue is bounded (SIGNIN_SEND_QUEUE_MAX jobs, retries included). When it is full, submit refuses the
job, and the caller still answers the same 200 (start is enumeration-safe). The refusal is logged as an
error. The queue lives in memory: a brain restart drops queued codes, and the user asks for a new one. The
jobs hold the plaintext email and code only in memory, as the request did.
"""

from __future__ import annotations

import heapq
import itertools
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

log = logging.getLogger("launcher.sender")

# work(job) -> None when finished, or (delay_seconds, next_job) to run next_job again after the delay
Work = Callable[[Any], "tuple[float, Any] | None"]


class Sender:
    def __init__(self, work: Work, maxsize: int, name: str = "int3-signin-sender"):
        self._work, self._maxsize, self._name = work, maxsize, name
        self._cv = threading.Condition()
        self._ready: deque = deque()
        self._delayed: list = []  # heap of (due monotonic, seq, job)
        self._seq = itertools.count()
        self._busy = False
        self._thread: threading.Thread | None = None

    def submit(self, job) -> bool:
        """Queue a job; never blocks. False (logged) when the queue is full."""
        with self._cv:
            if len(self._ready) + len(self._delayed) + self._busy >= self._maxsize:
                log.error("sign-in send queue full (%s jobs); a code was not queued", self._maxsize)
                return False
            self._ready.append(job)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name=self._name, daemon=True)
                self._thread.start()
            self._cv.notify_all()
        return True

    def pending(self) -> int:
        with self._cv:
            return len(self._ready) + len(self._delayed) + self._busy

    def drain(self, timeout: float = 30.0) -> bool:
        """Wait until no job is queued, delayed or running (tests, shutdown). True if drained in time."""
        with self._cv:
            return self._cv.wait_for(lambda: not (self._ready or self._delayed or self._busy), timeout)

    def _run(self) -> None:
        while True:
            with self._cv:
                while True:
                    now = time.monotonic()
                    while self._delayed and self._delayed[0][0] <= now:
                        self._ready.append(heapq.heappop(self._delayed)[2])
                    if self._ready:
                        job = self._ready.popleft()
                        self._busy = True
                        break
                    self._cv.wait(timeout=(self._delayed[0][0] - now) if self._delayed else None)
            again = None
            try:
                again = self._work(job)
            except Exception:  # the work function should not raise; never let one job stop the thread
                log.exception("sign-in send job failed")
            with self._cv:
                self._busy = False
                if again is not None:
                    delay, nxt = again
                    heapq.heappush(self._delayed, (time.monotonic() + max(delay, 0.0), next(self._seq), nxt))
                self._cv.notify_all()
