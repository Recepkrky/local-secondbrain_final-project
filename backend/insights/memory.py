"""Continuous memory summaries for closed segments and contexts.

Closed segments with >= 5 active minutes are summarized by the local LLM (<= 2 sentences, each
citing item numbers; capped at 12 model summaries per hour and gated by `budget()`). Shorter closed
segments receive a deterministic summary from their top 3 titles without calling the model.
Context summaries are rebuilt from the newest <= 8 segment summaries when >= 2 new ones exist and
the previous context summary is at least 3 hours old (<= 4 sentences citing segment summaries).
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import CancelledError
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any

from pydantic import Field, ValidationError, field_validator
from sqlalchemy import func, or_, not_, select
from sqlalchemy.orm import Session, sessionmaker

from backend.AI.tools import Strict, structured
from backend.database.main import (
    BrowserCaptureRecord,
    BrowserResource,
    Chunk,
    Context,
    DesktopActivity,
    File,
    FileEvent,
    Segment,
    Summary,
)
from backend.fileTrack.pipeline import hash_file, read_document
from backend.insights import store
from backend.server.jobs import budget

NOISE_PREFIX = "noise: "
MIN_LLM_SEGMENT_SECONDS = 300.0
MAX_MODEL_SUMMARIES_PER_HOUR = 12
CONTEXT_SUMMARY_MAX_SEGMENTS = 8
CONTEXT_SUMMARY_MIN_NEW_SEGMENTS = 2
CONTEXT_SUMMARY_MIN_AGE = timedelta(hours=3)
MAX_SEGMENT_ITEMS = 8
MAX_EXCERPTS = 2
MAX_EXCERPT_CHARS = 400

READING_TEXT_KEYS: dict[str, tuple[str, ...]] = {
    "arxiv": ("abstract",),
    "medium": ("content",),
    "google_docs": ("content",),
    "github": ("content",),
}

SEGMENT_SUMMARY_PROMPT = (
    "Summarize this closed work segment in 1 to 2 concise sentences stating what the user worked on. "
    "Every sentence MUST cite one or more 1-based item numbers from `items` in its `sources` list. "
    "Use only the provided items and excerpts; never invent facts or source numbers."
)

CONTEXT_SUMMARY_PROMPT = (
    "Summarize this ongoing context in 1 to 4 concise sentences covering: what this work is, "
    "what was done, and what looks open. "
    "Every sentence MUST cite one or more 1-based segment numbers from `segments` in its `sources` list. "
    "Use only the provided segment summaries; never invent facts or source numbers."
)


class CitedSentence(Strict):
    text: str = Field(min_length=1, max_length=400)
    sources: list[int] = Field(default_factory=list, max_length=6)

    @field_validator("text", mode="before")
    @classmethod
    def clip_text(cls, value: Any) -> Any:
        return value.strip()[:400] if isinstance(value, str) else value

    @field_validator("sources", mode="before")
    @classmethod
    def clip_sources(cls, value: Any) -> Any:
        return value[:6] if isinstance(value, list) else value


class SegmentSummaryOut(Strict):
    sentences: list[CitedSentence] = Field(default_factory=list, max_length=2)

    @field_validator("sentences", mode="before")
    @classmethod
    def clip_sentences(cls, value: Any) -> Any:
        return value[:2] if isinstance(value, list) else value


class ContextSummaryOut(Strict):
    sentences: list[CitedSentence] = Field(default_factory=list, max_length=4)

    @field_validator("sentences", mode="before")
    @classmethod
    def clip_sentences(cls, value: Any) -> Any:
        return value[:4] if isinstance(value, list) else value


def extract_capture_text(adapter: str, payload: dict[str, Any]) -> str:
    """Read text content from a browser capture payload (data['data'])."""
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        return ""
    keys = READING_TEXT_KEYS.get(adapter, ("content", "abstract"))
    for key in keys:
        raw = data.get(key)
        if isinstance(raw, str) and raw.strip():
            return " ".join(raw.split())
    return ""


def read_indexed_file_excerpt(
    db: Session,
    file_row: File,
    *,
    search_engine: Any = None,
    max_chars: int = MAX_EXCERPT_CHARS,
) -> str | None:
    """Safely read a short excerpt from an indexed file matching its stored hash."""
    if file_row.index_status != "indexed":
        return None
    chunk = db.scalar(
        select(Chunk).where(Chunk.file_id == file_row.id).order_by(Chunk.chunk_index.asc()).limit(1)
    )
    if search_engine is not None and chunk is not None:
        try:
            text = search_engine._read_chunk(file_row, chunk, {})
            if text:
                return " ".join(text.split())[:max_chars]
        except Exception:
            pass
    try:
        path = Path(file_row.path)
        if not path.is_file() or hash_file(path) != file_row.hash:
            return None
        doc = read_document(path)
        if chunk is not None and chunk.section_index is not None and 0 <= chunk.section_index < len(doc.sections):
            section = doc.sections[chunk.section_index]
            if chunk.start_char is not None and chunk.end_char is not None:
                snippet = section.text[chunk.start_char:chunk.end_char]
                if snippet.strip():
                    return " ".join(snippet.split())[:max_chars]
        combined = " ".join(s.text for s in doc.sections if s.text.strip())
        return " ".join(combined.split())[:max_chars] if combined.strip() else None
    except Exception:
        return None


def _not_noise(model: Any) -> Any:
    return or_(model.assignment_reason.is_(None), not_(model.assignment_reason.like(f"{NOISE_PREFIX}%")))


def gather_segment_evidence(
    db: Session,
    segment: Segment,
    *,
    search_engine: Any = None,
) -> dict[str, Any]:
    """Collect non-noise items, numbered sources, <= 2 short excerpts, and an input hash."""
    ctx_name = ""
    if segment.context_id is not None:
        ctx = db.get(Context, segment.context_id)
        if ctx is not None:
            ctx_name = ctx.name

    # Aggregate desktop windows, browser captures, and file events for this segment.
    desktop_agg: dict[tuple[str, str], dict[str, Any]] = {}
    desktop_rows = db.scalars(
        select(DesktopActivity)
        .where(DesktopActivity.segment_id == segment.id, DesktopActivity.type == "active", _not_noise(DesktopActivity))
        .order_by(DesktopActivity.started_at.asc())
    ).all()
    for row in desktop_rows:
        title = " ".join((row.window_title or row.application or "").split())[:160]
        if not title:
            continue
        app = (row.application or "Desktop").strip()
        dur = 0.0
        if row.ended_at is not None:
            dur = max(0.0, (store.utc(row.ended_at) - store.utc(row.started_at)).total_seconds())
        key = (title, app)
        entry = desktop_agg.setdefault(key, {
            "table": "desktop_activities",
            "id": row.id,
            "title": title,
            "label": app,
            "seconds": 0.0,
            "file_id": row.file_id,
        })
        entry["seconds"] += dur
        if entry["file_id"] is None and row.file_id is not None:
            entry["file_id"] = row.file_id

    capture_rows = db.execute(
        select(BrowserCaptureRecord, BrowserResource)
        .join(BrowserResource, BrowserResource.id == BrowserCaptureRecord.resource_id)
        .where(BrowserCaptureRecord.segment_id == segment.id, _not_noise(BrowserCaptureRecord))
        .order_by(BrowserCaptureRecord.occurred_at.asc())
    ).all()
    capture_agg: dict[str, dict[str, Any]] = {}
    for capture, resource in capture_rows:
        raw = capture.data if isinstance(capture.data, dict) else {}
        adapter = str(raw.get("adapter") or resource.adapter or "web")
        title = " ".join(str(raw.get("title") or resource.title or resource.url or "").split())[:160]
        if not title:
            continue
        text = extract_capture_text(adapter, raw)
        key = resource.url or title
        entry = capture_agg.setdefault(key, {
            "table": "browser_captures",
            "id": capture.id,
            "title": title,
            "label": adapter,
            "url": resource.url,
            "seconds": 30.0,
            "excerpt": "",
        })
        entry["seconds"] += 15.0
        if text and len(text) > len(entry["excerpt"]):
            entry["excerpt"] = text[:MAX_EXCERPT_CHARS]

    file_rows = db.scalars(
        select(FileEvent)
        .where(FileEvent.segment_id == segment.id, _not_noise(FileEvent))
        .order_by(FileEvent.occurred_at.asc())
    ).all()
    file_agg: dict[str, dict[str, Any]] = {}
    for row in file_rows:
        path = row.path or ""
        name = Path(path).name if path else f"file #{row.file_id or row.id}"
        entry = file_agg.setdefault(path or str(row.id), {
            "table": "files" if row.file_id is not None else "file_events",
            "id": row.file_id if row.file_id is not None else row.id,
            "title": name[:160],
            "label": f"file ({row.type})",
            "path": path,
            "seconds": 30.0,
            "file_id": row.file_id,
        })
        entry["seconds"] += 15.0

    combined = list(desktop_agg.values()) + list(capture_agg.values()) + list(file_agg.values())
    combined.sort(key=lambda item: (-item["seconds"], item["title"]))
    top_items = combined[:MAX_SEGMENT_ITEMS]

    if not top_items and (segment.title or "").strip():
        top_items = [{
            "table": "segments",
            "id": segment.id,
            "title": (segment.title or "").strip()[:160],
            "label": "segment",
            "seconds": float(segment.active_seconds or 0.0),
        }]

    sources: list[dict[str, Any]] = []
    prompt_items: list[dict[str, Any]] = []
    excerpts: list[dict[str, Any]] = []

    for idx, item in enumerate(top_items, 1):
        src: dict[str, Any] = {
            "number": idx,
            "table": item["table"],
            "id": item["id"],
            "title": item["title"],
        }
        if item.get("url"):
            src["url"] = item["url"]
        if item.get("path"):
            src["path"] = item["path"]
        sources.append(src)
        prompt_items.append({
            "number": idx,
            "title": item["title"],
            "label": item["label"],
            "seconds": round(item["seconds"]),
        })

    # Up to 2 short excerpts from reading captures first, then touched indexed files.
    for idx, item in enumerate(top_items, 1):
        if len(excerpts) >= MAX_EXCERPTS:
            break
        if item.get("excerpt"):
            excerpts.append({
                "source": idx,
                "title": item["title"],
                "excerpt": item["excerpt"][:MAX_EXCERPT_CHARS],
            })

    if len(excerpts) < MAX_EXCERPTS:
        seen_file_ids: set[int] = set()
        for idx, item in enumerate(top_items, 1):
            if len(excerpts) >= MAX_EXCERPTS:
                break
            fid = item.get("file_id")
            if fid is None or fid in seen_file_ids:
                continue
            seen_file_ids.add(fid)
            frow = db.get(File, fid)
            if frow is None:
                continue
            snippet = read_indexed_file_excerpt(db, frow, search_engine=search_engine, max_chars=MAX_EXCERPT_CHARS)
            if snippet:
                excerpts.append({
                    "source": idx,
                    "title": item["title"],
                    "excerpt": snippet,
                })

    payload = {
        "segmentTitle": (segment.title or "")[:160],
        "contextName": ctx_name[:120],
        "activeMinutes": round(float(segment.active_seconds or 0.0) / 60.0, 1),
        "items": prompt_items,
        "excerpts": excerpts,
    }
    hash_input = {
        "segmentId": segment.id,
        "contextId": segment.context_id,
        "contextName": ctx_name,
        "segmentTitle": segment.title or "",
        "activeBucket": int((segment.active_seconds or 0.0) // 60),
        "sources": sources,
        "excerpts": [e["excerpt"] for e in excerpts],
    }
    return {
        "payload": payload,
        "sources": sources,
        "inputHash": store.stable_hash(hash_input),
    }


def _model_summaries_in_last_hour(db: Session, now: datetime) -> int:
    cutoff = store.utc(now) - timedelta(hours=1)
    return int(db.scalar(
        select(func.count())
        .select_from(Summary)
        .where(Summary.model != "deterministic", Summary.updated_at >= cutoff)
    ) or 0)


def _default_allow_optional() -> bool:
    try:
        return bool(budget().get("optionalAllowed", False))
    except Exception:
        return False


def summarize_segment(
    sessions: sessionmaker[Session],
    segment_id: int,
    *,
    generate: Callable[..., Any] = structured,
    allow_optional: Callable[[], bool] = _default_allow_optional,
    search_engine: Any = None,
    now: datetime | None = None,
    model_name: str = store.DEFAULT_MODEL_LABEL,
    job: Any = None,
) -> dict[str, Any]:
    """Summarize one closed segment into `summaries` (deterministic if < 5 min, LLM if >= 5 min)."""
    stamp = store.utc(now or datetime.now(timezone.utc))
    with sessions() as db:
        segment = db.get(Segment, segment_id)
        if segment is None:
            return {"status": "skipped", "reason": "missing"}
        if segment.status != "closed":
            return {"status": "skipped", "reason": "not_closed"}
        evidence = gather_segment_evidence(db, segment, search_engine=search_engine)
        sources = evidence["sources"]
        input_hash = evidence["inputHash"]
        active_seconds = float(segment.active_seconds or 0.0)
        if not sources:
            return {"status": "skipped", "reason": "no_sources"}

        existing = db.scalar(
            select(Summary).where(Summary.scope == "segment", Summary.ref_id == segment_id)
        )
        if existing is not None and existing.input_hash == input_hash:
            return {"status": "unchanged", "id": existing.id}

        # Short segments (< 5 active minutes): deterministic summary from top 3 titles.
        if active_seconds < MIN_LLM_SEGMENT_SECONDS:
            top3 = sources[:3]
            titles = "; ".join(f"{s['title']} [{s['number']}]" for s in top3)
            det_text = f"Worked on {titles}."[:1200]
            det_sources = top3
            mode = "deterministic"
        else:
            det_text = None
            det_sources = None
            mode = "model"
            fail_key = f"summary:segment:{segment_id}"
            if store.is_failed_same_input(db, fail_key, input_hash):
                return {"status": "skipped", "reason": "previously_failed"}
            if _model_summaries_in_last_hour(db, stamp) >= MAX_MODEL_SUMMARIES_PER_HOUR:
                return {"status": "skipped", "reason": "hourly_cap"}

    if det_text is not None and det_sources is not None:
        return _upsert_summary(
            sessions, scope="segment", ref_id=segment_id, text=det_text,
            sources=det_sources, input_hash=input_hash, model="deterministic", stamp=stamp,
        )

    if not allow_optional():
        return {"status": "skipped", "reason": "budget"}

    if job is not None:
        job.check(f"Summarizing segment {segment_id}")

    fail_key = f"summary:segment:{segment_id}"
    try:
        raw = generate(SEGMENT_SUMMARY_PROMPT, evidence["payload"], SegmentSummaryOut, tokens=220)
        parsed = raw if isinstance(raw, SegmentSummaryOut) else SegmentSummaryOut.model_validate(raw)
    except CancelledError:
        raise
    except (ValidationError, ValueError, RuntimeError, FileNotFoundError, TypeError) as error:
        with sessions.begin() as db:
            store.record_failure(db, fail_key, input_hash, f"{type(error).__name__}: {error}", stamp)
        return {"status": "failed", "error": type(error).__name__}

    valid, drops = store.validate_sentences(parsed.sentences, len(sources), max_sentences=2)
    if not valid:
        with sessions.begin() as db:
            store.record_failure(db, fail_key, input_hash, "No cited sentences survived validation", stamp)
        return {"status": "failed", "error": "no_cited_sentences", "drops": drops}

    text = store.format_cited_text(valid, max_chars=1200)
    return _upsert_summary(
        sessions, scope="segment", ref_id=segment_id, text=text,
        sources=sources, input_hash=input_hash, model=model_name, stamp=stamp,
    )


def summarize_context(
    sessions: sessionmaker[Session],
    context_id: int,
    *,
    generate: Callable[..., Any] = structured,
    allow_optional: Callable[[], bool] = _default_allow_optional,
    now: datetime | None = None,
    model_name: str = store.DEFAULT_MODEL_LABEL,
    job: Any = None,
    tz: tzinfo | None = None,
) -> dict[str, Any]:
    """Rebuild a context summary from its newest <= 8 segment summaries when >= 2 new ones exist
    and the previous context summary is at least 3 hours old."""
    stamp = store.utc(now or datetime.now(timezone.utc))
    local = store.local_tz(tz)

    with sessions() as db:
        context = db.get(Context, context_id)
        if context is None or context.status == "archived":
            return {"status": "skipped", "reason": "missing_context"}

        seg_rows = db.execute(
            select(Segment, Summary)
            .join(Summary, (Summary.scope == "segment") & (Summary.ref_id == Segment.id))
            .where(or_(Segment.embedding_model.is_(None), Segment.embedding_model.not_like("legacy:%")), Segment.context_id == context_id, Segment.status == "closed")
            .order_by(Segment.started_at.desc())
            .limit(CONTEXT_SUMMARY_MAX_SEGMENTS)
        ).all()
        if len(seg_rows) < CONTEXT_SUMMARY_MIN_NEW_SEGMENTS:
            return {"status": "skipped", "reason": "too_few_segments"}

        existing = db.scalar(
            select(Summary).where(Summary.scope == "context", Summary.ref_id == context_id)
        )
        if existing is not None:
            age = stamp - store.utc(existing.updated_at)
            if age < CONTEXT_SUMMARY_MIN_AGE:
                return {"status": "skipped", "reason": "too_recent"}
            prev_seg_ids = {
                s.get("segmentId") for s in (existing.sources or [])
                if isinstance(s, dict) and s.get("segmentId") is not None
            }
            new_count = sum(
                1 for seg, seg_sum in seg_rows
                if seg.id not in prev_seg_ids or store.utc(seg_sum.updated_at) > store.utc(existing.updated_at)
            )
            if new_count < CONTEXT_SUMMARY_MIN_NEW_SEGMENTS:
                return {"status": "skipped", "reason": "too_few_new"}

        sources: list[dict[str, Any]] = []
        prompt_segments: list[dict[str, Any]] = []
        hash_entries: list[dict[str, Any]] = []
        # Present chronologically oldest -> newest so the model sees progression clearly.
        ordered = list(reversed(seg_rows))
        for idx, (seg, seg_sum) in enumerate(ordered, 1):
            started_local = store.utc(seg.started_at).astimezone(local)
            title = (seg.title or f"Segment {seg.id}")[:140]
            sources.append({
                "number": idx,
                "table": "summaries",
                "id": seg_sum.id,
                "segmentId": seg.id,
                "title": f"{title} ({started_local.date().isoformat()})",
            })
            prompt_segments.append({
                "number": idx,
                "date": started_local.date().isoformat(),
                "title": title,
                "minutes": round(float(seg.active_seconds or 0.0) / 60.0, 1),
                "summary": seg_sum.text[:400],
            })
            hash_entries.append({"segmentId": seg.id, "inputHash": seg_sum.input_hash, "text": seg_sum.text})

        input_hash = store.stable_hash({
            "contextId": context_id,
            "contextName": context.name,
            "segments": hash_entries,
        })
        if existing is not None and existing.input_hash == input_hash:
            return {"status": "unchanged", "id": existing.id}

        fail_key = f"summary:context:{context_id}"
        if store.is_failed_same_input(db, fail_key, input_hash):
            return {"status": "skipped", "reason": "previously_failed"}
        if _model_summaries_in_last_hour(db, stamp) >= MAX_MODEL_SUMMARIES_PER_HOUR:
            return {"status": "skipped", "reason": "hourly_cap"}

        payload = {
            "contextName": context.name[:120],
            "segments": prompt_segments,
        }

    if not allow_optional():
        return {"status": "skipped", "reason": "budget"}

    if job is not None:
        job.check(f"Summarizing context {context_id}")

    fail_key = f"summary:context:{context_id}"
    try:
        raw = generate(CONTEXT_SUMMARY_PROMPT, payload, ContextSummaryOut, tokens=300)
        parsed = raw if isinstance(raw, ContextSummaryOut) else ContextSummaryOut.model_validate(raw)
    except CancelledError:
        raise
    except (ValidationError, ValueError, RuntimeError, FileNotFoundError, TypeError) as error:
        with sessions.begin() as db:
            store.record_failure(db, fail_key, input_hash, f"{type(error).__name__}: {error}", stamp)
        return {"status": "failed", "error": type(error).__name__}

    valid, drops = store.validate_sentences(parsed.sentences, len(sources), max_sentences=4)
    if not valid:
        with sessions.begin() as db:
            store.record_failure(db, fail_key, input_hash, "No cited sentences survived validation", stamp)
        return {"status": "failed", "error": "no_cited_sentences", "drops": drops}

    text = store.format_cited_text(valid, max_chars=1200)
    return _upsert_summary(
        sessions, scope="context", ref_id=context_id, text=text,
        sources=sources, input_hash=input_hash, model=model_name, stamp=stamp,
    )


def _upsert_summary(
    sessions: sessionmaker[Session],
    *,
    scope: str,
    ref_id: int,
    text: str,
    sources: list[dict[str, Any]],
    input_hash: str,
    model: str,
    stamp: datetime,
) -> dict[str, Any]:
    with sessions.begin() as db:
        row = db.scalar(select(Summary).where(Summary.scope == scope, Summary.ref_id == ref_id))
        if row is None:
            row = Summary(
                scope=scope,
                ref_id=ref_id,
                text=text[:1200],
                sources=sources,
                input_hash=input_hash,
                model=model,
                created_at=stamp,
                updated_at=stamp,
            )
            db.add(row)
            db.flush()
            action = "created"
        else:
            row.text = text[:1200]
            row.sources = sources
            row.input_hash = input_hash
            row.model = model
            row.updated_at = stamp
            db.flush()
            action = "updated"
        store.clear_failure(db, f"summary:{scope}:{ref_id}")
        return {"status": action, "id": row.id, "mode": "deterministic" if model == "deterministic" else "model"}


def refresh_memory(
    sessions: sessionmaker[Session],
    *,
    generate: Callable[..., Any] = structured,
    allow_optional: Callable[[], bool] = _default_allow_optional,
    search_engine: Any = None,
    now: datetime | None = None,
    model_name: str = store.DEFAULT_MODEL_LABEL,
    job: Any = None,
    segment_limit: int = 24,
    tz: tzinfo | None = None,
) -> dict[str, int]:
    """Summarize recent closed segments and rebuild eligible context summaries."""
    stamp = store.utc(now or datetime.now(timezone.utc))
    with sessions() as db:
        closed_ids = list(db.scalars(
            select(Segment.id)
            .where(or_(Segment.embedding_model.is_(None), Segment.embedding_model.not_like("legacy:%")), Segment.status == "closed")
            .order_by(Segment.started_at.desc())
            .limit(segment_limit)
        ))
        context_ids = list(db.scalars(
            select(Context.id).where(Context.status != "archived").order_by(Context.updated_at.desc())
        ))

    counts: dict[str, int] = defaultdict(int)
    model_blocked = False
    for seg_id in closed_ids:
        if job is not None:
            job.check()
        res = summarize_segment(
            sessions, seg_id, generate=generate,
            allow_optional=(lambda: False) if model_blocked else allow_optional,
            search_engine=search_engine, now=stamp, model_name=model_name, job=job,
        )
        counts[res["status"]] += 1
        if res.get("reason") in ("hourly_cap", "budget"):
            model_blocked = True

    if not model_blocked:
        for ctx_id in context_ids:
            if job is not None:
                job.check()
            res = summarize_context(
                sessions, ctx_id, generate=generate, allow_optional=allow_optional,
                now=stamp, model_name=model_name, job=job, tz=tz,
            )
            counts[f"context_{res['status']}"] += 1
            if res.get("reason") in ("hourly_cap", "budget"):
                break

    return dict(counts)
