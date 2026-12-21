"""Deterministic, Python-only signals that decide *why now* and gather candidate resources.

Signals:
1. `returned`     — latest segment's context had no segment for >= 5 days before it.
2. `long_running` — context has >= 30 active minutes on >= 3 distinct days in the last 10 days,
                    and no insight card for it in the last 3 days.
3. `resurface`    — indexed files the user opened/edited or reading captures with text last seen
                    >= 14 days ago with >= 3 minutes spent on them then, similar to the current
                    context's centroid (bge-small cosine >= RESURFACE_SIMILARITY_THRESHOLD).

TODO: add a `stuck` signal (many short visits to similar pages) and reminder-linked signals.
"""
from __future__ import annotations

from collections import OrderedDict, defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta, timezone, tzinfo
import math
from pathlib import Path
from threading import Lock
from typing import Any

import numpy as np
from sqlalchemy import not_, or_, select
from sqlalchemy.orm import Session

from backend.database.main import (
    BrowserCaptureRecord,
    BrowserResource,
    Context,
    DesktopActivity,
    File,
    FileEvent,
    Insight,
    Segment,
    Summary,
)
from backend.insights import memory, store

NOISE_PREFIX = "noise: "

RETURNED_GAP_DAYS = 5
LONG_RUNNING_WINDOW_DAYS = 10
LONG_RUNNING_MIN_SECONDS = 30 * 60.0
LONG_RUNNING_MIN_DAYS = 3
LONG_RUNNING_CARD_QUIET_DAYS = 3

RESURFACE_MIN_AGE_DAYS = 14
RESURFACE_MIN_ENGAGEMENT_SECONDS = 3 * 60.0
RESURFACE_TOP_K = 3
# Matches backend/context's 0.70 context-join similarity threshold: on the real database,
# unrelated documents score 0.43-0.66 with bge-small-en-v1.5 while related project/course files
# score 0.70-0.78.
RESURFACE_SIMILARITY_THRESHOLD = 0.70

READING_ADAPTERS: tuple[str, ...] = ("arxiv", "medium", "google_docs", "github")
MAX_TITLE_CACHE = 2048


class TitleEmbeddingCache:
    """In-memory LRU cache for bge-small embeddings of browser capture titles."""

    def __init__(self, encode: Callable[[list[str]], Any] | None = None, max_size: int = MAX_TITLE_CACHE) -> None:
        self._encode = encode
        self._max_size = max_size
        self._cache: OrderedDict[str, np.ndarray] = OrderedDict()
        self._lock = Lock()

    def embed(self, texts: list[str]) -> dict[str, np.ndarray]:
        if not texts or self._encode is None:
            return {}
        unique = list(dict.fromkeys(t for t in texts if t.strip()))
        if not unique:
            return {}
        with self._lock:
            missing = [t for t in unique if t not in self._cache]
        if missing:
            raw = np.asarray(self._encode(missing), dtype=np.float32)
            with self._lock:
                for text, vec in zip(missing, raw):
                    norm = float(np.linalg.norm(vec))
                    self._cache[text] = (vec / norm) if norm > 1e-12 else vec
                    self._cache.move_to_end(text)
                while len(self._cache) > self._max_size:
                    self._cache.popitem(last=False)
        with self._lock:
            return {t: self._cache[t] for t in unique if t in self._cache}


def _not_noise(model: Any) -> Any:
    return or_(model.assignment_reason.is_(None), not_(model.assignment_reason.like(f"{NOISE_PREFIX}%")))


def context_centroid(
    db: Session,
    context_id: int,
    *,
    up_to: datetime | None = None,
) -> np.ndarray | None:
    """Weighted unit-length bge-small centroid for a context from its segments up to `up_to`."""
    query = select(Segment.centroid, Segment.active_seconds).where(
        Segment.context_id == context_id,
        Segment.centroid.is_not(None),
    )
    if up_to is not None:
        query = query.where(or_(Segment.embedding_model.is_(None), Segment.embedding_model.not_like("legacy:%")), Segment.started_at <= store.utc(up_to))
    rows = db.execute(query).all()
    if not rows:
        return None
    acc: np.ndarray | None = None
    for blob, seconds in rows:
        if not blob:
            continue
        vec = np.frombuffer(blob, dtype=np.float32)
        if vec.size == 0:
            continue
        weight = max(float(seconds or 1.0), 1.0)
        if acc is None:
            acc = np.zeros_like(vec, dtype=np.float32)
        if vec.shape == acc.shape:
            acc += vec * weight
    if acc is None:
        return None
    norm = float(np.linalg.norm(acc))
    if norm <= 1e-12:
        return None
    return acc / norm


def recent_context_candidates(
    db: Session,
    context_id: int,
    *,
    before: datetime | None = None,
    since: datetime | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Gather numbered representative resources (files, reading captures, summaries) for a context."""
    seg_query = select(Segment).where(or_(Segment.embedding_model.is_(None), Segment.embedding_model.not_like("legacy:%")), Segment.context_id == context_id)
    if before is not None:
        seg_query = seg_query.where(or_(Segment.embedding_model.is_(None), Segment.embedding_model.not_like("legacy:%")), Segment.started_at < store.utc(before))
    if since is not None:
        seg_query = seg_query.where(or_(Segment.embedding_model.is_(None), Segment.embedding_model.not_like("legacy:%")), Segment.started_at >= store.utc(since))
    segments = list(db.scalars(seg_query.order_by(Segment.started_at.desc()).limit(12)))
    if not segments:
        return []
    seg_ids = [s.id for s in segments]

    candidates: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, Any]] = set()

    # 1. Reading captures with text
    captures = db.execute(
        select(BrowserCaptureRecord, BrowserResource)
        .join(BrowserResource, BrowserResource.id == BrowserCaptureRecord.resource_id)
        .where(BrowserCaptureRecord.segment_id.in_(seg_ids), _not_noise(BrowserCaptureRecord))
        .order_by(BrowserCaptureRecord.occurred_at.desc())
    ).all()
    for capture, resource in captures:
        if len(candidates) >= limit:
            break
        raw = capture.data if isinstance(capture.data, dict) else {}
        adapter = str(raw.get("adapter") or resource.adapter or "")
        text = memory.extract_capture_text(adapter, raw)
        if not text:
            continue
        key = ("browser_captures", resource.url or capture.id)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        candidates.append({
            "table": "browser_captures",
            "id": capture.id,
            "title": (resource.title or resource.url or adapter)[:160],
            "url": resource.url,
            "kind": adapter,
        })

    # 2. Indexed files touched in those segments
    file_events = db.execute(
        select(FileEvent, File)
        .join(File, File.id == FileEvent.file_id)
        .where(
            FileEvent.segment_id.in_(seg_ids),
            File.index_status == "indexed",
            _not_noise(FileEvent),
        )
        .order_by(FileEvent.occurred_at.desc())
    ).all()
    for _, frow in file_events:
        if len(candidates) >= limit:
            break
        key = ("files", frow.id)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        candidates.append({
            "table": "files",
            "id": frow.id,
            "title": Path(frow.path).name[:160],
            "path": frow.path,
            "kind": "file",
        })

    # 3. Fallback: recent segment summaries or segments themselves
    if len(candidates) < limit:
        summaries = {
            s.ref_id: s
            for s in db.scalars(select(Summary).where(Summary.scope == "segment", Summary.ref_id.in_(seg_ids)))
        }
        for seg in segments:
            if len(candidates) >= limit:
                break
            seg_sum = summaries.get(seg.id)
            if seg_sum is not None:
                key = ("summaries", seg_sum.id)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                candidates.append({
                    "table": "summaries",
                    "id": seg_sum.id,
                    "title": (seg.title or f"Segment {seg.id}")[:160],
                    "kind": "segment_summary",
                })
            elif seg.title:
                key = ("segments", seg.id)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                candidates.append({
                    "table": "segments",
                    "id": seg.id,
                    "title": seg.title[:160],
                    "kind": "segment",
                })

    for idx, cand in enumerate(candidates, 1):
        cand["number"] = idx
    return candidates


def detect_returned(
    db: Session,
    *,
    now: datetime,
    context_id: int | None = None,
    latest_segment: Segment | None = None,
    tz: tzinfo | None = None,
) -> dict[str, Any] | None:
    """Signal 1: latest segment's context had no segment for >= 5 days before it."""
    stamp = store.utc(now)
    local = store.local_tz(tz)

    seg = latest_segment
    if seg is None:
        query = select(Segment).where(or_(Segment.embedding_model.is_(None), Segment.embedding_model.not_like("legacy:%")), Segment.context_id.is_not(None), Segment.started_at <= stamp)
        if context_id is not None:
            query = query.where(or_(Segment.embedding_model.is_(None), Segment.embedding_model.not_like("legacy:%")), Segment.context_id == context_id)
        seg = db.scalar(query.order_by(Segment.started_at.desc()).limit(1))
    if seg is None or seg.context_id is None:
        return None

    context = db.get(Context, seg.context_id)
    if context is None or context.status == "archived":
        return None

    prev = db.scalar(
        select(Segment)
        .where(
            Segment.context_id == seg.context_id,
            Segment.started_at < store.utc(seg.started_at),
            Segment.id != seg.id,
        )
        .order_by(Segment.started_at.desc())
        .limit(1)
    )
    if prev is None:
        return None

    prev_end = store.utc(prev.ended_at or prev.started_at)
    gap = store.utc(seg.started_at) - prev_end
    if gap < timedelta(days=RETURNED_GAP_DAYS):
        return None

    gap_days = max(RETURNED_GAP_DAYS, int(round(gap.total_seconds() / 86400.0)))
    local_day = stamp.astimezone(local).date().isoformat()
    candidates = recent_context_candidates(db, context.id, before=store.utc(seg.started_at), limit=5)

    return {
        "signal": "returned",
        "contextId": context.id,
        "contextName": context.name,
        "strength": round(min(1.0, 0.5 + math.log1p(gap_days) / 5.0), 3),
        "facts": f"Back to {context.name} after {gap_days} days",
        "candidates": candidates,
        "dedupeKey": f"returned:{context.id}:{local_day}",
        "meta": {"gapDays": gap_days, "segmentId": seg.id},
    }


def detect_long_running(
    db: Session,
    context_id: int,
    *,
    now: datetime,
    tz: tzinfo | None = None,
    recent_card_exists: bool | None = None,
) -> dict[str, Any] | None:
    """Signal 2: >= 30 active minutes on >= 3 distinct days in the last 10 days,
    and no insight card for this context in the last 3 days."""
    stamp = store.utc(now)
    local = store.local_tz(tz)
    context = db.get(Context, context_id)
    if context is None or context.status == "archived":
        return None

    if recent_card_exists is None:
        quiet_cutoff = stamp - timedelta(days=LONG_RUNNING_CARD_QUIET_DAYS)
        recent_card_exists = db.scalar(
            select(Insight.id)
            .where(Insight.context_id == context_id, Insight.created_at >= quiet_cutoff)
            .limit(1)
        ) is not None
    if recent_card_exists:
        return None

    window_start = stamp - timedelta(days=LONG_RUNNING_WINDOW_DAYS)
    segments = list(db.scalars(
        select(Segment)
        .where(
            Segment.context_id == context_id,
            Segment.started_at <= stamp,
            Segment.started_at >= window_start,
        )
        .order_by(Segment.started_at.desc())
    ))
    if not segments:
        return None

    total_seconds = sum(float(s.active_seconds or 0.0) for s in segments)
    distinct_days = {store.utc(s.started_at).astimezone(local).date() for s in segments}
    if total_seconds < LONG_RUNNING_MIN_SECONDS or len(distinct_days) < LONG_RUNNING_MIN_DAYS:
        return None

    minutes = max(1, round(total_seconds / 60.0))
    local_day = stamp.astimezone(local).date().isoformat()
    candidates = recent_context_candidates(db, context.id, since=window_start, before=stamp + timedelta(seconds=1), limit=5)

    return {
        "signal": "long_running",
        "contextId": context.id,
        "contextName": context.name,
        "strength": round(min(1.0, 0.4 + min(minutes / 240.0, 0.4) + min(len(distinct_days) / 10.0, 0.2)), 3),
        "facts": f"{minutes} active minutes on {context.name} across {len(distinct_days)} days in the last {LONG_RUNNING_WINDOW_DAYS} days",
        "candidates": candidates,
        "dedupeKey": f"long_running:{context.id}:{local_day}",
        "meta": {"minutes": minutes, "days": len(distinct_days)},
    }


def _reconstruct_file_vector(embeddings: Any, file_row: File) -> np.ndarray | None:
    if embeddings is None:
        return None
    try:
        embeddings.load_indexes()
        record = embeddings.records.get(str(file_row.id))
        if not record or record.get("hash") != file_row.hash:
            return None
        vec = np.asarray(embeddings.file_index.reconstruct(int(file_row.id)), dtype=np.float32)
        norm = float(np.linalg.norm(vec))
        return (vec / norm) if norm > 1e-12 else None
    except Exception:
        return None


def detect_resurface(
    db: Session,
    context_id: int,
    *,
    now: datetime,
    embeddings: Any = None,
    title_cache: TitleEmbeddingCache | None = None,
    threshold: float = RESURFACE_SIMILARITY_THRESHOLD,
    exclude_dedupe_keys: set[str] | None = None,
) -> dict[str, Any] | None:
    """Signal 3: files opened/edited or reading captures with text last seen >= 14 days ago
    with >= 3 minutes spent on them then, similar to the context's centroid.

    Score = similarity * log(1 + days) * log(1 + engagement_minutes).
    """
    stamp = store.utc(now)
    context = db.get(Context, context_id)
    if context is None or context.status == "archived":
        return None

    centroid = context_centroid(db, context_id, up_to=stamp)
    if centroid is None:
        return None

    age_cutoff = stamp - timedelta(days=RESURFACE_MIN_AGE_DAYS)
    existing_keys = set(exclude_dedupe_keys or ())
    if exclude_dedupe_keys is None:
        existing_keys = set(db.scalars(
            select(Insight.dedupe_key).where(Insight.dedupe_key.like("resurface:%"))
        ))

    # --- Precompute segment durations and per-segment item counts for fair attribution ---
    seg_seconds: dict[int, float] = {
        int(sid): float(sec or 0.0)
        for sid, sec in db.execute(
            select(Segment.id, Segment.active_seconds).where(or_(Segment.embedding_model.is_(None), Segment.embedding_model.not_like("legacy:%")), Segment.started_at <= stamp)
        ).all()
    }

    # --- Candidate pool 1: indexed files opened/edited ---
    file_last_seen: dict[int, datetime] = {}
    file_direct_sec: dict[int, float] = defaultdict(float)
    file_segments: dict[int, set[int]] = defaultdict(set)
    seg_file_count: dict[int, set[int]] = defaultdict(set)

    for row in db.scalars(
        select(DesktopActivity)
        .where(
            DesktopActivity.file_id.is_not(None),
            DesktopActivity.type == "active",
            DesktopActivity.started_at <= stamp,
            _not_noise(DesktopActivity),
        )
    ).all():
        fid = int(row.file_id)  # type: ignore[arg-type]
        ts = store.utc(row.ended_at or row.started_at)
        if fid not in file_last_seen or ts > file_last_seen[fid]:
            file_last_seen[fid] = ts
        if row.ended_at is not None:
            file_direct_sec[fid] += max(0.0, (store.utc(row.ended_at) - store.utc(row.started_at)).total_seconds())
        if row.segment_id is not None:
            file_segments[fid].add(int(row.segment_id))
            seg_file_count[int(row.segment_id)].add(fid)

    for row in db.scalars(
        select(FileEvent)
        .where(
            FileEvent.file_id.is_not(None),
            FileEvent.occurred_at <= stamp,
            _not_noise(FileEvent),
        )
    ).all():
        fid = int(row.file_id)  # type: ignore[arg-type]
        ts = store.utc(row.occurred_at)
        if fid not in file_last_seen or ts > file_last_seen[fid]:
            file_last_seen[fid] = ts
        if row.segment_id is not None:
            file_segments[fid].add(int(row.segment_id))
            seg_file_count[int(row.segment_id)].add(fid)

    old_file_ids = [fid for fid, ts in file_last_seen.items() if ts <= age_cutoff]
    scored: list[dict[str, Any]] = []

    if old_file_ids:
        indexed_files = list(db.scalars(
            select(File).where(File.id.in_(old_file_ids), File.index_status == "indexed")
        ))
        for frow in indexed_files:
            dkey = f"resurface:files:{frow.id}"
            if dkey in existing_keys:
                continue
            attributed_sec = sum(
                seg_seconds.get(sid, 0.0) / max(1, len(seg_file_count[sid]))
                for sid in file_segments.get(frow.id, ())
            )
            engagement_sec = max(file_direct_sec.get(frow.id, 0.0), attributed_sec)
            if engagement_sec < RESURFACE_MIN_ENGAGEMENT_SECONDS:
                continue
            vec = _reconstruct_file_vector(embeddings, frow)
            if vec is None and title_cache is not None:
                vec = title_cache.embed([Path(frow.path).name]).get(Path(frow.path).name)
            if vec is None or vec.shape != centroid.shape:
                continue
            sim = float(np.dot(vec, centroid))
            if sim < threshold:
                continue
            days = (stamp - file_last_seen[frow.id]).total_seconds() / 86400.0
            eng_minutes = engagement_sec / 60.0
            score = sim * math.log1p(days) * math.log1p(eng_minutes)
            scored.append({
                "table": "files",
                "id": frow.id,
                "title": Path(frow.path).name[:160],
                "path": frow.path,
                "kind": "file",
                "daysAgo": round(days, 1),
                "similarity": round(sim, 3),
                "minutes": round(eng_minutes, 1),
                "score": score,
                "dedupeKey": dkey,
            })

    # --- Candidate pool 2: reading captures with text ---
    cap_rows = db.execute(
        select(BrowserCaptureRecord, BrowserResource)
        .join(BrowserResource, BrowserResource.id == BrowserCaptureRecord.resource_id)
        .where(
            BrowserResource.adapter.in_(READING_ADAPTERS),
            BrowserCaptureRecord.occurred_at <= stamp,
            _not_noise(BrowserCaptureRecord),
        )
        .order_by(BrowserCaptureRecord.occurred_at.asc())
    ).all()

    by_resource: dict[int, dict[str, Any]] = {}
    seg_cap_count: dict[int, set[int]] = defaultdict(set)
    for capture, resource in cap_rows:
        raw = capture.data if isinstance(capture.data, dict) else {}
        adapter = str(raw.get("adapter") or resource.adapter or "")
        text = memory.extract_capture_text(adapter, raw)
        if not text:
            continue
        ts = store.utc(capture.occurred_at)
        payload_data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
        explicit_sec = 0.0
        for field in ("readingSeconds", "watchedSeconds", "durationSeconds"):
            val = payload_data.get(field)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and val > explicit_sec:
                explicit_sec = float(val)
        entry = by_resource.setdefault(resource.id, {
            "captureId": capture.id,
            "resourceId": resource.id,
            "adapter": adapter,
            "title": (resource.title or resource.url or adapter)[:160],
            "url": resource.url,
            "lastSeen": ts,
            "explicitSec": 0.0,
            "segments": set(),
        })
        if ts >= entry["lastSeen"]:
            entry["lastSeen"] = ts
            entry["captureId"] = capture.id
        entry["explicitSec"] = max(entry["explicitSec"], explicit_sec)
        if capture.segment_id is not None:
            entry["segments"].add(int(capture.segment_id))
            seg_cap_count[int(capture.segment_id)].add(resource.id)

    old_reads = [entry for entry in by_resource.values() if entry["lastSeen"] <= age_cutoff]
    if old_reads and title_cache is not None:
        title_vecs = title_cache.embed([entry["title"] for entry in old_reads])
        for entry in old_reads:
            dkey = f"resurface:browser_captures:{entry['captureId']}"
            if dkey in existing_keys:
                continue
            attributed_sec = sum(
                seg_seconds.get(sid, 0.0) / max(1, len(seg_cap_count[sid]))
                for sid in entry["segments"]
            )
            engagement_sec = max(entry["explicitSec"], attributed_sec)
            if engagement_sec < RESURFACE_MIN_ENGAGEMENT_SECONDS:
                continue
            vec = title_vecs.get(entry["title"])
            if vec is None or vec.shape != centroid.shape:
                continue
            sim = float(np.dot(vec, centroid))
            if sim < threshold:
                continue
            days = (stamp - entry["lastSeen"]).total_seconds() / 86400.0
            eng_minutes = engagement_sec / 60.0
            score = sim * math.log1p(days) * math.log1p(eng_minutes)
            scored.append({
                "table": "browser_captures",
                "id": entry["captureId"],
                "title": entry["title"],
                "url": entry["url"],
                "kind": entry["adapter"],
                "daysAgo": round(days, 1),
                "similarity": round(sim, 3),
                "minutes": round(eng_minutes, 1),
                "score": score,
                "dedupeKey": dkey,
            })

    if not scored:
        return None

    scored.sort(key=lambda item: (-item["score"], -item["similarity"], str(item["id"])))
    top = scored[:RESURFACE_TOP_K]
    candidates: list[dict[str, Any]] = []
    for idx, item in enumerate(top, 1):
        cand: dict[str, Any] = {
            "number": idx,
            "table": item["table"],
            "id": item["id"],
            "title": item["title"],
            "kind": item["kind"],
            "daysAgo": item["daysAgo"],
            "similarity": item["similarity"],
            "minutes": item["minutes"],
        }
        if item.get("path"):
            cand["path"] = item["path"]
        if item.get("url"):
            cand["url"] = item["url"]
        candidates.append(cand)

    lead = top[0]
    days_label = max(RESURFACE_MIN_AGE_DAYS, int(round(lead["daysAgo"])))
    if len(top) == 1:
        facts = f"Related to {context.name}: {lead['title']} (last seen {days_label} days ago)"
    else:
        facts = f"{len(top)} older items related to {context.name} (last seen {days_label}+ days ago)"

    return {
        "signal": "resurface",
        "contextId": context.id,
        "contextName": context.name,
        "strength": round(min(1.0, lead["similarity"]), 3),
        "facts": facts[:300],
        "candidates": candidates,
        "dedupeKey": lead["dedupeKey"],
        "meta": {"topScore": round(lead["score"], 3), "threshold": threshold},
    }


def collect_signals(
    db: Session,
    context_id: int,
    *,
    now: datetime,
    tz: tzinfo | None = None,
    latest_segment: Segment | None = None,
    embeddings: Any = None,
    title_cache: TitleEmbeddingCache | None = None,
    resurface_threshold: float = RESURFACE_SIMILARITY_THRESHOLD,
    recent_card_exists: bool | None = None,
    exclude_resurface_keys: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Run all three deterministic signals for `context_id` and return fired signals strongest-first."""
    fired: list[dict[str, Any]] = []
    for sig in (
        detect_returned(db, now=now, context_id=context_id, latest_segment=latest_segment, tz=tz),
        detect_long_running(db, context_id, now=now, tz=tz, recent_card_exists=recent_card_exists),
        detect_resurface(
            db, context_id, now=now, embeddings=embeddings, title_cache=title_cache,
            threshold=resurface_threshold, exclude_dedupe_keys=exclude_resurface_keys,
        ),
    ):
        if sig is not None:
            fired.append(sig)
    fired.sort(key=lambda item: -item["strength"])
    return fired
