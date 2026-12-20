"""Independent collection batches. Only the recorder's schedule or a user calls review."""
import sys
import time
import traceback
from datetime import datetime, timezone
from threading import Event, Thread

from . import pipeline, review


class ContextJob:
    def __init__(self, sessions, encode, model_name, ongoing=None, on_update=None,
                 max_batch=pipeline.MAX_BATCH, wait=20, clock=time.monotonic):
        self.sessions, self.encode, self.model_name = sessions, encode, model_name
        self.ongoing = ongoing or (lambda: None)
        self.on_update = on_update or (lambda result: None)
        self.max_batch, self.wait, self.clock = max_batch, wait, clock
        self._stop, self._wake = Event(), Event()
        self._thread = Thread(target=self._loop, name="observation-batches", daemon=True)
        self.state, self.error, self.last_run = "starting", None, None
        self.deadline = clock() + wait

    def start(self):
        self.state = "running"
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread.ident is not None:
            self._thread.join()
        self.state = "stopped"

    def trigger(self):
        self._wake.set()

    def status(self):
        status = {"state": self.state}
        if self.last_run:
            status["lastRun"] = self.last_run.astimezone().isoformat(timespec="seconds")
        if self.error:
            status["error"] = self.error
        return status

    def batch(self, force=False):
        if not force and self.clock() < self.deadline:
            with self.sessions() as db:
                if len(pipeline.snapshot(db, self.max_batch)) < self.max_batch:
                    return 0
        self.deadline = self.clock() + self.wait
        result = pipeline.run(self.sessions, self.encode, self.model_name, ongoing=self.ongoing(), limit=self.max_batch)
        if result["changed"]:
            self.on_update(result)
        return result["count"]

    def review(self, job, *, manual=False):
        result = review.run(self.sessions, self.model_name, job, manual=manual)
        from . import context_review
        try:
            result["contextsReviewed"] = context_review.run(self.sessions, self.model_name, job, manual=manual)
            result["changed"] = result["changed"] or bool(result["contextsReviewed"])
        except (ValueError, RuntimeError, FileNotFoundError) as exc:
            result["reviewError"] = str(exc)[:240]
        self.last_run = datetime.now(timezone.utc)
        self.error = result.get("reviewError")
        if result["changed"]:
            self.on_update(result)
        return result

    def run_now(self, job):
        job.check("Flushing current observations")
        while self.batch(force=True) == self.max_batch:
            job.check("Flushing current observations")
        return self.review(job, manual=True)

    def _loop(self):
        while not self._stop.is_set():
            self._wake.clear()
            try:
                if self.batch() == self.max_batch:
                    continue
                self.state = "running"
            except Exception as exc:
                traceback.print_exc(file=sys.stderr)
                self.state, self.error = "failed", str(exc)
                self._stop.wait(2)
            self._wake.wait(max(0, min(1, self.deadline-self.clock())))
