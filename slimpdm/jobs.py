"""
A single-worker job queue, for work the web UI cannot do inside a request.

A compile runs for hours; an HTTP request cannot. So an action starts a job,
returns its id, and the page polls. The log is captured as it goes, so the page
can show progress rather than a spinner.

**One worker, deliberately.** There is one SolidWorks, and two compiles would
fight over it -- documents open under one run resolving references for the
other is exactly the wrong-geometry hazard the whole system is built to avoid
(DECISIONS.md 5.1). Jobs queue; they do not run alongside each other. Fast
operations that never touch SolidWorks still go through the queue, because
`merge` reads a vault that a running compile may be about to write.

Nothing here knows what a compile IS. It runs a callable, captures what it
prints, and records how it ended -- so the server drives the same functions the
CLI drives, and neither becomes the untested path.
"""

from __future__ import annotations

import io
import contextlib
import queue
import threading
import traceback
from datetime import datetime, timezone
from typing import Callable, Optional

QUEUED, RUNNING, DONE, FAILED, CANCELLED = "queued", "running", "done", "failed", "cancelled"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Job:
    def __init__(self, jid: int, kind: str, label: str, fn: Callable, detail: dict):
        self.id = jid
        self.kind = kind          # compile | merge | fetch | site
        self.label = label        # what a person would call it
        self.detail = detail      # the arguments, for display
        self._fn = fn
        self.state = QUEUED
        self.rc: Optional[int] = None
        self.error = ""
        self.queued_at = _now()
        self.started_at = ""
        self.finished_at = ""
        self._buf = io.StringIO()
        self._lock = threading.Lock()

    @property
    def log(self) -> str:
        with self._lock:
            return self._buf.getvalue()

    def as_dict(self, with_log: bool = False) -> dict:
        d = {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "detail": self.detail,
            "state": self.state,
            "rc": self.rc,
            "error": self.error,
            "queued_at": self.queued_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }
        if with_log:
            d["log"] = self.log
        return d

    def _run(self) -> None:
        self.state = RUNNING
        self.started_at = _now()
        # Tee rather than swallow: the terminal running the server stays a
        # usable view of what is happening, which matters when a compile is an
        # hour long and the browser is closed.
        tee = _Tee(self._buf, self._lock)
        try:
            with contextlib.redirect_stdout(tee), contextlib.redirect_stderr(tee):
                self.rc = self._fn()
            self.state = DONE if not self.rc else FAILED
        except Exception:
            self.state = FAILED
            self.error = traceback.format_exc()
            tee.write("\n" + self.error)
        finally:
            self.finished_at = _now()


class _Tee(io.TextIOBase):
    """Writes to the job's buffer and to the real stdout."""

    def __init__(self, buf: io.StringIO, lock: threading.Lock):
        import sys

        self._buf, self._lock, self._out = buf, lock, sys.__stdout__

    def write(self, s: str) -> int:
        with self._lock:
            self._buf.write(s)
        try:
            self._out.write(s)
            self._out.flush()
        except Exception:
            pass
        return len(s)

    def flush(self) -> None:
        pass


class Runner:
    """The queue and its one worker. Started lazily on the first submit."""

    def __init__(self):
        self._q: queue.Queue = queue.Queue()
        self._jobs: dict = {}
        self._next = 1
        self._lock = threading.Lock()
        self._worker: Optional[threading.Thread] = None

    def submit(self, kind: str, label: str, fn: Callable, detail: dict) -> Job:
        with self._lock:
            job = Job(self._next, kind, label, fn, detail)
            self._jobs[job.id] = job
            self._next += 1
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(
                    target=self._loop, name="slimpdm-worker", daemon=True
                )
                self._worker.start()
        self._q.put(job)
        return job

    def _loop(self) -> None:
        while True:
            job = self._q.get()
            try:
                job._run()
            finally:
                self._q.task_done()

    def get(self, jid: int) -> Optional[Job]:
        return self._jobs.get(jid)

    def all(self) -> list:
        return [self._jobs[k] for k in sorted(self._jobs, reverse=True)]

    def busy(self) -> Optional[Job]:
        for j in self._jobs.values():
            if j.state == RUNNING:
                return j
        return None

    def waiting(self) -> int:
        return sum(1 for j in self._jobs.values() if j.state == QUEUED)


RUNNER = Runner()
