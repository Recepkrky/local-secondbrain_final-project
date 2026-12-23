"""Run one classifier per process, advancing virtual time only between completed operations."""
from contextlib import ExitStack
from datetime import datetime, timezone
from importlib import import_module
import json
import os
from pathlib import Path
from time import perf_counter, process_time
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend import debug
from backend.activity.browser.schema import BrowserCapture
from backend.activity.browser.storage import save_capture
from backend.activity.desktop.spans import FocusSpan
from backend.AI import llm, provider, tools
from backend.database.main import initialize_database, Segment, DesktopActivity, BrowserCaptureRecord, Context
from backend.embedding.main import OnnxModel, MODEL_DIR, MODEL_NAME
from backend.server.history import record_span
from backend.server.jobs import Queue, Schedule, budget

SOURCES = (DesktopActivity, BrowserCaptureRecord)


class ReplayQueue(Queue):
    def __init__(self):
        self.submitted = []
        super().__init__(resources=budget)

    def submit(self, *args, **kwargs):
        job = super().submit(*args, **kwargs)
        self.submitted.append(job)
        return job

    def drain(self):
        for job in self.submitted:
            job.future.result()
            if job.state == "skipped":
                debug.trace("skipped_period", key=job.key, **budget())
        self.submitted.clear()


def store(sessions, event):
    data = event["payload"]
    if event["source"] == "browser":
        receipt = save_capture(BrowserCapture.model_validate(data), sessions)
        return BrowserCaptureRecord.__tablename__, receipt["id"], receipt["duplicate"]
    span = FocusSpan(**{**data, **{k: datetime.fromisoformat(data[k]) for k in ("started_at", "ended_at")}})
    return DesktopActivity.__tablename__, record_span(sessions, span)["id"], False


def snapshot(sessions, before):
    # Keep the first closed membership only. Later reviews may split an existing segment.
    with sessions() as db:
        for source in SOURCES:
            query = select(source.id, source.segment_id).join(Segment, Segment.id == source.segment_id).where(
                Segment.status == "closed")
            for key, segment in db.execute(query):
                before.setdefault((source.__tablename__, key), segment)


def export(sessions, folder, receipts, before):
    with sessions() as db:
        final = {(source.__tablename__, key): (seg, ctx, why) for source in SOURCES
                 for key, seg, ctx, why in db.execute(select(source.id, source.segment_id, source.context_id,
                                                            source.assignment_reason))}
        with (folder / "assignments.jsonl").open("w") as stream:
            for key, ref in receipts.items():
                seg, ctx, why = final[ref]
                print(json.dumps(dict(key=key, ref=ref, before=before.get(ref), segment=seg, goal=ctx,
                                      reason=why), ensure_ascii=False), file=stream)
        segments = [{k: getattr(s, k) for k in ("id", "title", "status", "anchor", "started_at", "ended_at",
                     "context_id", "assignment_method", "assignment_reason", "assignment_scores", "decisions")}
                    for s in db.scalars(select(Segment))]
        contexts = {c.id: c.name for c in db.scalars(select(Context))}
        (folder / "groups.json").write_text(json.dumps(dict(segments=segments, contexts=contexts),
                                                      ensure_ascii=False, indent=2, default=str))


def run(events, variant, folder, *, think=False):
    debug.require_debug()
    package = "backend.context." + ("comparison." if variant == "recep" else "")
    module = import_module(package + "job")
    keywords = import_module(package + "keywords")
    gguf = Path(os.getenv("SECOND_BRAIN_MODEL_PATH", str(llm.DEFAULT_MODEL_PATH))).expanduser()
    for path in (MODEL_DIR / "onnx/model.onnx", MODEL_DIR / "tokenizer.json", gguf):
        if not path.is_file():
            raise FileNotFoundError(path)
    start, cpu = perf_counter(), process_time()
    engine = create_engine(f"sqlite:///{folder / 'replay.sqlite'}")
    initialize_database(engine)
    sessions = sessionmaker(bind=engine)
    now = events[0]["at"] // 3600 * 3600
    spans = iter((datetime.fromisoformat(e["payload"]["started_at"]), e["at"])
                 for e in events if e["source"] == "desktop" and e["payload"]["kind"] == "active")
    active = next(spans, None)
    seen, before, receipts = {}, {}, {}
    model = OnnxModel()

    def ongoing():
        nonlocal active
        while active and active[1] <= now:
            active = next(spans, None)
        return active[0] if active and active[0].timestamp() <= now else None

    def encode(texts):
        t = perf_counter()
        vectors = model.encode(texts)
        debug.trace("embed", at=now, texts=texts, seconds=perf_counter() - t)
        return vectors

    def generate(prompt, payload, schema, tokens=256):
        t = perf_counter()
        debug.trace("request", at=now, schema=schema.__name__, prompt=prompt, payload=payload, tokens=tokens)
        try:
            answer = tools.structured(prompt, payload, schema, tokens, think=think)
        except Exception as exc:
            debug.trace("model_error", at=now, error=repr(exc), seconds=perf_counter() - t)
            raise
        debug.trace("validated", at=now, answer=answer.model_dump(), seconds=perf_counter() - t)
        return answer

    original_enrich = keywords.enrich

    def enrich(db, items, rows, **kwargs):
        original_enrich(db, items, rows, **kwargs)
        for item in items:
            refs = tuple(item.refs)
            if seen.get(refs) != item.text:
                seen[refs] = item.text
                debug.trace("item", at=now, refs=refs, text=item.text, anchors=sorted(item.anchors),
                            weak=item.weak, seconds=item.seconds)

    def timed(stage, original):
        def execute(*args, **kwargs):
            if stage == "review":
                snapshot(sessions, before)
                kwargs["generate"] = generate
            t = perf_counter()
            result = original(*args, now=datetime.fromtimestamp(now, timezone.utc), **kwargs)
            debug.trace(stage, at=now, seconds=perf_counter() - t, result=result)
            return result
        return execute

    runner = module.ContextJob(sessions, encode, MODEL_NAME, ongoing=ongoing)
    with ExitStack() as stack:
        stack.callback(engine.dispose)
        stack.callback(export, sessions, folder, receipts, before)
        for obj, name, replacement in [
            (module, "monotonic", lambda: now), (provider, "get", lambda: {"provider": "builtin"}),
            (module.pipeline, "run", timed("batch", module.pipeline.run)),
            (module.review, "run", timed("review", module.review.run)), (keywords, "enrich", enrich),
        ]:
            stack.enter_context(patch.object(obj, name, replacement))
        queue = ReplayQueue()
        stack.callback(queue.close)
        schedule = Schedule(sessions, queue, runner.review, lambda job: None, clock=lambda: now)
        idle = now + runner.interval

        def flush(reason):
            debug.trace("flush", at=now, reason=reason, rows=runner._pending,
                        waited=now - runner._first if runner._first is not None else None)

        def advance(until):
            nonlocal now, idle
            while True:
                deadline = idle if runner._first is None else runner._first + runner.batch_seconds
                tick = min(deadline, schedule.due["review"])
                if tick > until:
                    break
                now = tick
                if tick == schedule.due["review"]:
                    flush("hourly")
                    schedule.tick()
                    queue.drain()
                    debug.trace("resources", at=now, **budget())
                else:
                    flush("timer" if runner._pending else "idle")
                    runner.run_now()
                idle = now + runner.interval
            now = until

        for index, event in enumerate(events):
            advance(event["at"])
            table, key, duplicate = store(sessions, event)
            receipts[event["key"]] = (table, key)
            debug.trace("receipt", at=now, key=event["key"], ref=[table, key], duplicate=duplicate)
            if not duplicate:
                runner.trigger()
            if runner._due():
                flush("count")
                runner.run_now()
                idle = now + runner.interval
            if index % 500 == 0:
                print(f"{variant} {index}/{len(events)} deliveries", flush=True)
        advance(now + 12 * 3600)
        with sessions() as db:
            pending = (len(db.scalars(module.review._pending(MODEL_NAME)).all()) if variant == "hakan"
                       else len(module.review.questions(db, MODEL_NAME)[0]))
        return dict(variant=variant, embedding=MODEL_NAME, gguf=str(gguf.resolve()), modelBytes=gguf.stat().st_size,
                    contextTokens=llm.context_tokens(), device=llm.inference_device(), remainingReviewCandidates=pending,
                    wallSeconds=perf_counter() - start, cpuSeconds=process_time() - cpu)
