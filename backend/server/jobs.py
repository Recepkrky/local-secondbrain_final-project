"""One non-preemptive inference worker. Only the recorder owns the two fixed schedules."""
import os
import subprocess
import time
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
QWEN_9B = "Qwen3.5-9B-Q4_K_M.gguf"


def _setting(name, default, minimum=0):
    try:
        value = int(os.getenv(name, str(default)))
        return value if value >= minimum else default
    except ValueError:
        return default


def _nvidia_stats():
    """(total MiB, free MiB, utilization %) of the first NVIDIA GPU, or None without nvidia-smi."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.total,memory.free,utilization.gpu",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True,
                             timeout=2, check=True).stdout
        total, free, utilization = (int(float(part)) for part in out.splitlines()[0].split(","))
        return total, free, utilization
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def budget():
    """Available memory already excludes resident allocations. Estimates aren't OS limits."""
    path = Path(os.getenv("SECOND_BRAIN_MODEL_PATH", llm.DEFAULT_MODEL_PATH)).expanduser()
    try:
        size = path.stat().st_size // MIB if path.is_file() else 0
    except OSError:
        size = 0
    tokens = llm.context_tokens()
    # Qwen3.5-9B has 8 full attention layers, 4 KV heads, 256-wide K/V and fp16 cache.
    # Gemma 4 E2B stays below that: llama.cpp reports 144 MiB for 8192 tokens.
    kv_rate = 32 if path == llm.DEFAULT_MODEL_PATH or path.name == QWEN_9B else 128
    kv = tokens * _setting("CORE_KV_KIB_PER_TOKEN", kv_rate, 1) // 1024
    reserve = _setting("CORE_RESERVE_MIB", 768)
    rss = psutil.Process().memory_info().rss // MIB
    available = psutil.virtual_memory().available // MIB
    limit = _setting("CORE_MAX_RSS_MIB", 0)
    # Loaded weights and the active KV cache are already reflected in free memory.
    device = llm.inference_device()
    cold = llm._model is None
    layers = llm.gpu_layers() if cold else 0
    extra = 256 + (kv + size if cold else 0)
    gpu_total, gpu_free, gpu_use = (_nvidia_stats() if device == "gpu-offload" or layers else None) or (None, None, None)
    # Estimate offloaded weights only for the known 32-block GGUF (Gemma keeps over half of
    # its weights, the per-layer embeddings, in RAM even with every layer offloaded). Keep the
    # whole cache in the RAM estimate and allow scratch space on both devices.
    ram_extra = extra
    if cold and layers and gpu_free is not None and path.name == QWEN_9B:
        share = 32 if layers < 0 else min(32, layers)
        ram_extra -= min(size * share // 32, max(0, gpu_free - kv - 512))
    gpu_room = gpu_free is None or gpu_free >= _setting("CORE_GPU_RESERVE_MIB", 256)
    return dict(availableMiB=available, rssMiB=rss, reserveMiB=reserve, ggufMiB=size,
                loaded=llm._model is not None, contextTokens=tokens, estimatedKVMiB=kv,
                estimatedExtraMiB=ram_extra, maxRssMiB=limit, device=device, gpuMemoryMiB=gpu_total,
                gpuFreeMiB=gpu_free, gpuUtilization=gpu_use, optionalAllowed=available >= reserve + ram_extra
                and (not limit or rss + extra <= limit) and gpu_room)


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
    retry_at: float = 0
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
        from backend import debug
        if debug.DEBUG:
            debug.trace("job_finished", key=job.key, state=state, error=error, elapsed=self.clock() - job.created)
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
                if job.retry_at > now:
                    continue
                if allowed is None:
                    try:
                        allowed = self.resources()["optionalAllowed"]
                    except (ValueError, OSError, psutil.Error):
                        allowed = False
                if not allowed:
                    if job.key in PERIODS or job.key == "insights-auto":
                        job.progress = "Insufficient memory. Waiting for next scheduled period"
                        self._finish(job, "skipped", {"skipped": "memory"})
                        continue
                    if job.key.startswith("link-"):
                        job.retry_at = now + 900
                        job.state = "deferred"
                        job.progress = "Insufficient memory. Retrying in 15 minutes"
                        continue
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
                from backend import debug
                if debug.DEBUG:
                    debug.trace("job_started", key=job.key, priority=job.priority, wait=self.clock() - job.created)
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
