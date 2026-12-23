# Comparison file — Recep baseline at 1ccd7bf. Run against a separate test database only.
"""The context pipeline in the background of the backend that records (it holds the recorder lock, so
two backends never build segments from the same rows)."""
import sys
import traceback
from collections import OrderedDict
from collections.abc import Callable
from datetime import datetime, timezone
from threading import Event, Lock, Thread
from time import monotonic
from typing import Any

import numpy as np
from sqlalchemy.orm import Session, sessionmaker

from . import pipeline, review

INTERVAL_SECONDS = 300.0  # with no new rows: how soon a session is noticed to have closed
# New rows are handled in batches (as in Hakan's flow): a run once BATCH_SIZE rows arrived, or
# BATCH_SECONDS after the first of them, not one run per window switch or capture.
BATCH_SIZE = 32
BATCH_SECONDS = 20.0
CACHE_SIZE = 4096         # embedded texts kept in memory; the open session's titles repeat every run


class ContextJob:
    def __init__(self, sessions: sessionmaker[Session], encode: Callable[[list[str]], Any], model_name: str,
                 ongoing: Callable[[], datetime | None] | None = None,
                 on_update: Callable[[dict[str, Any]], None] | None = None,
                 interval: float = INTERVAL_SECONDS, batch_size: int = BATCH_SIZE,
                 batch_seconds: float = BATCH_SECONDS) -> None:
        self.sessions = sessions
        self.model_name = model_name
        self.ongoing = ongoing or (lambda: None)
        self.on_update = on_update or (lambda result: None)
        self.interval = interval
        self.batch_size = batch_size
        self.batch_seconds = batch_seconds
        self._pending = 0
        self._first: float | None = None   # monotonic time of the first row not run yet
        self._pending_lock = Lock()
        self._encode = encode
        self._cache: OrderedDict[str, np.ndarray] = OrderedDict()
        self._cache_lock = Lock()
        self._wake = Event()
        self._stop = Event()
        self._thread = Thread(target=self._loop, name="contexts", daemon=True)
        self.state = "starting"
        self.last_run: datetime | None = None
        self.last_result: dict[str, Any] | None = None
        self.error: str | None = None


    def start(self) -> None:
        self._thread.start()
        self.state = "running"


    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread.ident is not None:
            self._thread.join(timeout=30)
        self.state = "stopped"


    def trigger(self) -> None:
        """A new row was recorded: counted toward the next batch (run on the job's own thread)."""
        with self._pending_lock:
            self._pending += 1
            if self._first is None:
                self._first = monotonic()
        self._wake.set()  # the loop re-reads the deadline; it runs only when the batch is due


    def _due(self) -> bool:
        with self._pending_lock:
            return self._pending >= self.batch_size or (
                self._first is not None and monotonic() - self._first >= self.batch_seconds)


    def _wait_seconds(self) -> float:
        with self._pending_lock:
            if self._first is None:
                return self.interval
            return max(0.0, self._first + self.batch_seconds - monotonic())


    def run_now(self, job: Any = None, *, manual: bool = True) -> dict[str, Any]:
        """Run on the calling thread; runs never overlap. With a `job` (Update now, or the hourly job of
        backend/server/jobs.py) the local model then checks the least certain decisions (review.py)."""
        if job is not None:
            job.check("Building segments")
        with self._pending_lock:  # rows recorded from here on belong to the next batch
            self._pending, self._first = 0, None
        result = pipeline.run(self.sessions, self.encode, self.model_name, ongoing=self.ongoing(),
                              classify_contexts=job is not None, defer_latest=job is not None and manual, defer_open=job is not None)
        if job is not None and manual:
            from sqlalchemy import select
            from backend.database.main import Segment
            with self.sessions() as db:
                result["deferredLatest"] = db.scalar(select(Segment.id).limit(1)) is not None
        if job is not None:
            checked = review.run(self.sessions, self.model_name, job, defer_latest=manual)
            result = {**result, "review": checked, "changed": bool(result.get("changed") or checked.get("changed"))}
        self._finished(result)
        return result


    def review(self, job: Any) -> dict[str, Any]:
        """The hourly job (backend/server/jobs.py)."""
        return self.run_now(job, manual=False)


    def status(self) -> dict[str, Any]:
        status: dict[str, Any] = {"state": self.state}
        if self.last_run is not None:
            status["lastRun"] = self.last_run.astimezone().isoformat(timespec="seconds")
        return {**status, "error": self.error} if self.error else status


    def encode(self, texts: list[str]) -> np.ndarray:
        with self._cache_lock:
            missing = [text for text in texts if text not in self._cache]
        if missing:
            vectors = np.asarray(self._encode(missing), dtype=np.float32)
            with self._cache_lock:
                for text, vector in zip(missing, vectors):
                    self._cache[text] = vector
                    self._cache.move_to_end(text)
        with self._cache_lock:
            found = {text: self._cache[text] for text in texts if text in self._cache}
            while len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
        return np.asarray([found[text] for text in texts], dtype=np.float32)


    def _finished(self, result: dict[str, Any]) -> None:
        self.last_run, self.last_result, self.error = datetime.now(timezone.utc), result, None
        if self.state == "failed":
            self.state = "running"
        if result.get("changed"):
            self.on_update(result)


    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_now()
            except Exception as error:  # keep the backend up; the next run tries again
                traceback.print_exc(file=sys.stderr)
                self.state, self.error = "failed", f"{type(error).__name__}: {error}"
            # Wait for a full batch, the batch deadline, or (no new rows) the idle interval.
            while not self._stop.is_set():
                wait = self._wait_seconds()
                if wait <= 0:
                    break
                if not self._wake.wait(wait):
                    break  # deadline or idle interval reached
                self._wake.clear()
                if self._due():
                    break
