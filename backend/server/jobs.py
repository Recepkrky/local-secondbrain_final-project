"""One non-preemptive inference worker. Only the recorder owns the two fixed schedules."""
import os
import time
import subprocess
from functools import lru_cache
from collections import deque
from concurrent.futures import CancelledError, Future
from dataclasses import dataclass, field
from pathlib import Path
from threading import Condition, Event, Thread
from typing import Callable
from uuid import uuid4

import psutil

from backend.AI import llm
from backend.database.main import RuntimeState

USER, REVIEW, LINK, ASSIST = range(4)
PERIODS = {"review": 3600, "assist": 7200}
MIB = 1024**2


def _setting(name, default, minimum=0):
    try:
        value = int(os.getenv(name, str(default)))
        return value if value >= minimum else default
    except ValueError:
        return default


@lru_cache(maxsize=1)
def _nvidia_stats(time_bucket):
    """Device-wide snapshot for a single NVIDIA adapter. Cache for five seconds."""
    try:
        output = subprocess.run(["nvidia-smi", "--query-gpu=memory.total,memory.free,utilization.gpu",
                                 "--format=csv,noheader,nounits"],
                                timeout=1, check=True, capture_output=True, text=True)
        total, free, utilization = map(int, output.stdout.strip().split(","))
        return total, free, utilization
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, None, None


def budget():
    """Available memory already excludes resident allocations. Estimates aren't OS limits."""
    path = Path(os.getenv("SECOND_BRAIN_MODEL_PATH", llm.DEFAULT_MODEL_PATH)).expanduser()
    try:
        size = path.stat().st_size // MIB if path.is_file() else 0
    except OSError:
        size = 0
    tokens = _setting("SECOND_BRAIN_N_CTX", 4096, 1)
    kv = tokens * _setting("CORE_KV_KIB_PER_TOKEN", 128, 1) // 1024
    reserve = _setting("CORE_RESERVE_MIB", 768)
    rss = psutil.Process().memory_info().rss // MIB
    available = psutil.virtual_memory().available // MIB
    limit = _setting("CORE_MAX_RSS_MIB", 0)
    # Include projected remaining context allocation even after a partial warmup.
    extra = 256 + kv + (size if llm._model is None else 0)
    device = llm.inference_device()
    gpu = device == "gpu-offload"
    if device == "unloaded":
        try:
            gpu = bool(llm.gpu_layers())
        except (ImportError, OSError, ValueError, RuntimeError):
            gpu = False
    total, free, utilization = _nvidia_stats(int(time.monotonic() // 5)) if gpu else (None, None, None)
    gpu_extra = extra if device == "unloaded" else 256
    return dict(availableMiB=available, rssMiB=rss, reserveMiB=reserve, ggufMiB=size,
                loaded=llm._model is not None, contextTokens=tokens, estimatedKVMiB=kv,
                estimatedExtraMiB=extra, maxRssMiB=limit, device=device, gpuMemoryMiB=total, gpuFreeMiB=free,
                gpuUtilization=utilization, optionalAllowed=available >= reserve + extra
                and (free is None or free >= gpu_extra)
                and (not limit or rss + extra <= limit))


@dataclass
class Job:
    key: str
    priority: int
    work: Callable
    created: float
    dependencies: tuple = ()
    id: str = field(default_factory=lambda: uuid4().hex)
    future: Future = field(default_factory=Future)
    cancelled: Event = field(default_factory=Event)
    state: str = "queued"
    progress: str = ""
    error: str | None = None

    def check(self, progress=""):
        if self.cancelled.is_set():
            raise CancelledError()
        if progress:
            self.progress = progress

    def info(self):
        return dict(id=self.id, key=self.key, priority=self.priority, state=self.state,
                    progress=self.progress, error=self.error, dependencies=[j.id for j in self.dependencies])


class Queue:
    def __init__(self, clock=time.monotonic, resources=budget):
        self.clock, self.resources = clock, resources
        self.condition = Condition()
        self.active: dict[str, Job] = {}
        self.last_aged = False
        self.history = deque(maxlen=40)
        self.closed = False
        self.worker = Thread(target=self._loop, daemon=True, name="inference")
        self.worker.start()

    def submit(self, key, priority, work, dependencies=()):
        with self.condition:
            if self.closed:
                raise CancelledError()
            if key in self.active:
                job = self.active[key]
                if priority < job.priority:
                    job.priority = priority
                    if job.state != "running":
                        job.work = work
            else:
                job = Job(key, priority, work, self.clock(), tuple(dependencies))
                self.active[key] = job
            # A user request cannot wait forever on an optional, budget-deferred dependency.
            pending = list(job.dependencies)
            while pending:
                dependency = pending.pop()
                if not dependency.future.done() and dependency.priority > job.priority:
                    dependency.priority = job.priority
                    pending.extend(dependency.dependencies)
            self.condition.notify_all()
            return job

    def cancel(self, identifier):
        with self.condition:
            for job in self.active.values():
                if job.id == identifier:
                    job.cancelled.set()
                    self.condition.notify_all()
                    return True
        return False

    def status(self):
        with self.condition:
            return {"jobs": [j.info() for j in self.active.values()] + list(self.history),
                    "resources": self.resources()}

    def _finish(self, job, state, value=None, error=None):
        job.state = state
        if error:
            job.error = str(error)[:300]
        self.active.pop(job.key)
        self.history.appendleft(job.info())
        if error:
            job.future.set_exception(error)
        else:
            job.future.set_result(value)

    def _choose(self):
        ready = []
        now = self.clock()
        allowed = None
        for job in list(self.active.values()):
            if job.cancelled.is_set():
                self._finish(job, "cancelled", error=CancelledError())
                continue
            if any(not j.future.done() for j in job.dependencies):
                job.progress = "Waiting for dependencies"
                continue
            if any(j.future.exception() for j in job.dependencies):
                self._finish(job, "failed", error=RuntimeError("Dependency failed"))
                continue
            if job.priority != USER:
                if allowed is None:
                    try:
                        allowed = self.resources()["optionalAllowed"]
                    except (ValueError, OSError, psutil.Error):
                        allowed = False
                if not allowed:
                    job.state = "deferred"
                    job.progress = "Waiting for available memory"
                    continue
            job.state = "queued"
            job.progress = ""
            # Age one level per minute. FIFO breaks ties with newly arriving user work.
            ready.append(job)
        # A backlog of aged jobs must still yield to an arriving chat.
        def order(job):
            age = 0 if self.last_aged else int((now - job.created) / 60)
            return max(0, job.priority - age), job.created
        chosen = min(ready, key=order, default=None)
        if chosen:
            self.last_aged = order(chosen)[0] < chosen.priority
        return chosen

    def _loop(self):
        while True:
            with self.condition:
                job = self._choose()
                if job is None:
                    if self.closed:
                        return
                    self.condition.wait(timeout=2 if self.active else None)
                    continue
                job.state = "running"
            try:
                job.check()
                result = job.work(job)
                job.check()
            except Exception as exc:
                with self.condition:
                    self._finish(job, "cancelled" if isinstance(exc, CancelledError) else "failed", error=exc)
            else:
                with self.condition:
                    self._finish(job, "done", result)

    def close(self):
        with self.condition:
            self.closed = True
            for job in self.active.values():
                job.cancelled.set()
            self.condition.notify_all()
        self.worker.join()


class Schedule:
    """Preserve phase across restarts. Skip offline slots and coalesce late ticks."""
    def __init__(self, sessions, queue, review, assist, clock=time.time):
        self.clock, self.queue, self.sessions = clock, queue, sessions
        self.actions = {"review": (REVIEW, review), "assist": (ASSIST, assist)}
        now = clock()
        with sessions.begin() as db:
            self.due = {}
            for name, interval in PERIODS.items():
                state = db.get(RuntimeState, name)
                due = state.value if state else now + interval
                if due <= now:
                    due += (1 + (now - due) // interval) * interval
                self.due[name] = due
                db.merge(RuntimeState(key=name, value=due))

    def tick(self):
        now = self.clock()
        for name, interval in PERIODS.items():
            if now < self.due[name]:
                continue
            with self.sessions.begin() as db:
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
                state = db.get(RuntimeState, name)
                self.due[name] = state.value
                if state.value > now:
                    continue
                state.value += (1 + (now - state.value) // interval) * interval
                self.due[name] = state.value
            self.queue.submit(name, *self.actions[name])
