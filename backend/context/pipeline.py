"""Build BGE segments only. Hourly and manual goal decisions live in review.py."""
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Any

import numpy as np
from sqlalchemy import and_, delete, not_, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from backend.database.main import (
    BrowserCaptureRecord, BrowserResource, DesktopActivity, FileEvent, MediaSpanRecord, Segment,
)

from .flow import SESSION_GAP, Decision, Draft, sessions_of, threads
from .items import TERMINALS, Rows, build_items, generic_terminal_titles, utc

TABLES: dict[str, Any] = {
    "desktop_activities": DesktopActivity, "browser_captures": BrowserCaptureRecord, "file_events": FileEvent,
}
NOISE = "noise: "                     # assignment_reason prefix of rows that say nothing about the work
GENERIC_LOOKBACK = timedelta(days=30)  # terminal titles seen this far back decide what is generic
ENRICH_MARGIN = timedelta(hours=1)
NAME_LENGTH = 60

# Runs and the user's edits change the same rows; one at a time.
WRITE_LOCK = Lock()

Encode = Callable[[list[str]], Any]


def to_blob(vector: np.ndarray) -> bytes:
    return np.asarray(vector, dtype=np.float32).tobytes()


def from_blob(blob: bytes | None) -> np.ndarray | None:
    return None if not blob else np.frombuffer(blob, dtype=np.float32)


def context_name(anchor: str | None, title: str) -> tuple[str, str]:
    """(name, name_source) for a context a segment opens."""
    if anchor:
        return anchor.split(":", 1)[1][:NAME_LENGTH], "anchor"
    title = title.strip()
    return (title if len(title) <= NAME_LENGTH else title[: NAME_LENGTH - 1].rstrip() + "…"), "title"


def _unprocessed(model: Any, active: set[int]) -> Any:
    fresh = and_(
        model.segment_id.is_(None),
        or_(model.assignment_reason.is_(None), not_(model.assignment_reason.like(f"{NOISE}%"))),
        or_(model.assignment_method.is_(None), model.assignment_method != "user"),
    )
    return or_(fresh, model.segment_id.in_(active)) if active else fresh


def _load(db: Session, now: datetime) -> dict[str, Any]:
    active = set(db.scalars(select(Segment.id).where(Segment.status == "active")))
    desktop = [dict(row._mapping) for row in db.execute(
        select(DesktopActivity.id, DesktopActivity.application, DesktopActivity.window_title, DesktopActivity.type,
               DesktopActivity.started_at, DesktopActivity.ended_at, DesktopActivity.segment_id, DesktopActivity.data)
        .where(_unprocessed(DesktopActivity, active)))]
    capture_columns = (BrowserCaptureRecord.id, BrowserCaptureRecord.occurred_at, BrowserResource.adapter,
                       BrowserResource.type, BrowserResource.title, BrowserCaptureRecord.data, BrowserCaptureRecord.segment_id)
    captures = [dict(row._mapping) for row in db.execute(
        select(*capture_columns).join(BrowserResource, BrowserResource.id == BrowserCaptureRecord.resource_id)
        .where(_unprocessed(BrowserCaptureRecord, active)))]
    files = [dict(row._mapping) for row in db.execute(
        select(FileEvent.id, FileEvent.type, FileEvent.path, FileEvent.occurred_at, FileEvent.segment_id)
        .where(_unprocessed(FileEvent, active)))]

    moments = [utc(r["started_at"]) for r in desktop] + [utc(r["occurred_at"]) for r in captures]
    enrich: list[dict[str, Any]] = []
    if moments:
        batch = {row["id"] for row in captures}
        enrich = [dict(row._mapping) for row in db.execute(
            select(*capture_columns).join(BrowserResource, BrowserResource.id == BrowserCaptureRecord.resource_id)
            .where(BrowserCaptureRecord.occurred_at.between(min(moments) - ENRICH_MARGIN, max(moments) + ENRICH_MARGIN)))
            if row.id not in batch]
    generic = generic_terminal_titles(db.scalars(
        select(DesktopActivity.window_title).where(DesktopActivity.application.in_(TERMINALS),
                                                   DesktopActivity.started_at >= now - GENERIC_LOOKBACK)))

    previous = {row.id: row for row in db.execute(
        select(Segment.id, Segment.context_id, Segment.assignment_method, Segment.assignment_reason)
        .where(Segment.id.in_(active)))} if active else {}
    return dict(rows=Rows(desktop, captures, files, enrich), generic=generic, previous=previous)


def _reuse(drafts: list[Draft], rows: Rows) -> dict[int, int]:
    """Draft index -> id of the open-session segment it shares most rows with."""
    owner: dict[tuple[str, Any], int] = {}
    for table, batch in (("desktop_activities", rows.desktop), ("browser_captures", rows.captures),
                         ("file_events", rows.files)):
        for row in batch:
            if row.get("segment_id") is not None:
                owner[(table, row["id"])] = row["segment_id"]
    overlaps = sorted(((count, index, segment_id)
                       for index, draft in enumerate(drafts)
                       for segment_id, count in Counter(owner[r] for r in draft.refs if r in owner).items()),
                      key=lambda entry: -entry[0])
    taken: dict[int, int] = {}
    used: set[int] = set()
    for _, index, segment_id in overlaps:
        if index not in taken and segment_id not in used:
            taken[index] = segment_id
            used.add(segment_id)
    return taken


def run(sessions: sessionmaker[Session], encode: Encode, model_name: str, *, now: datetime | None = None,
        ongoing: datetime | None = None) -> dict[str, Any]:
    """Process what is new; `ongoing` is the start of a window still in focus (not recorded yet),
    which keeps the last session open."""
    now = utc(now or datetime.now(timezone.utc))
    with WRITE_LOCK:
        with sessions() as db:
            loaded = _load(db, now)
        built = build_items(loaded["rows"], loaded["generic"])
        from .keywords import enrich
        with sessions.begin() as db:
            enrich(db, built.items, loaded["rows"])
        if not built.items and not built.noise:
            return {"changed": False}

        from .representations import embed_items
        embed_items(built.items, encode)

        drafts: list[Draft] = []
        spans = sessions_of(built.times)
        for number, (start, end) in enumerate(spans):
            last = number == len(spans) - 1
            open_ = last and (now - end < SESSION_GAP or (ongoing is not None and utc(ongoing) - end < SESSION_GAP))
            inside = [item for item in built.items if start <= item.start <= end]
            drafts += [Draft(group, closed=not open_) for group in threads(inside)] if inside else []
        drafts.sort(key=lambda draft: draft.start)
        reuse = _reuse(drafts, loaded["rows"])
        previous = loaded["previous"]

        decisions = []
        for index in range(len(drafts)):
            before = previous.get(reuse.get(index))
            if before and before.assignment_method == "user":
                decisions.append(Decision(before.context_id, "user", before.assignment_reason or "Moved by you"))
            else:
                decisions.append(Decision(None, None, "Awaiting scheduled context review"))
        return _write(sessions, now, model_name, built.noise, drafts, decisions, reuse, set(previous))


def _assign_rows(db: Session, targets: list[tuple[Any, Any]], segment_id: int | None, context_id: int | None,
                 method: str | None, reason: str, now: datetime, model_name: str | None) -> None:
    """Put rows (model, condition) in a segment and give them its context."""
    for model, condition in targets:
        db.execute(update(model).where(condition).values(
            segment_id=segment_id, context_id=context_id,
            assignment_status="assigned" if context_id is not None else "unassigned",
            assignment_method=method if context_id is not None else None,
            assignment_reason=reason, assigned_at=now, assignment_model=model_name, assignment_error=None,
            assignment_revision=model.assignment_revision + 1))


def _write(sessions: sessionmaker[Session], now: datetime, model_name: str, noise: dict[tuple[str, Any], str],
           drafts: list[Draft], decisions: list[Decision], reuse: dict[int, int], previous: set[int]) -> dict[str, Any]:
    with sessions.begin() as db:
        stale = previous - set(reuse.values())
        if stale:  # open-session segments that no longer exist; their rows are written below
            db.execute(delete(Segment).where(Segment.id.in_(stale)))

        segment_ids: list[int] = []
        for index, (draft, decision) in enumerate(zip(drafts, decisions)):
            context_id = decision.context_id
            method = decision.method if context_id is not None else None
            values = dict(
                context_id=context_id, started_at=draft.start, ended_at=draft.end,
                status="closed" if draft.closed else "active", title=draft.title[:300], anchor=draft.anchor,
                active_seconds=round(draft.seconds, 1), centroid=to_blob(draft.centroid), embedding_model=model_name,
                assignment_method=method, assignment_reason=decision.reason,
                assignment_scores=[], assigned_at=now)
            if index in reuse:
                segment_id = reuse[index]
                db.execute(update(Segment).where(Segment.id == segment_id).values(**values))
            else:
                segment = Segment(**values, decisions=[], unfinished_work=[])
                db.add(segment)
                db.flush()
                segment_id = segment.id
            segment_ids.append(segment_id)
            by_table: dict[str, list[Any]] = {}
            for table, row_id in draft.refs:
                by_table.setdefault(table, []).append(row_id)
            _assign_rows(db, [(TABLES[table], TABLES[table].id.in_(ids)) for table, ids in by_table.items()],
                         segment_id, context_id, method, decision.reason, now, model_name)

        by_reason: dict[tuple[str, str], list[Any]] = {}
        for (table, row_id), why in noise.items():
            by_reason.setdefault((table, why), []).append(row_id)
        for (table, why), ids in by_reason.items():
            model = TABLES[table]
            db.execute(update(model).where(model.id.in_(ids)).values(
                segment_id=None, context_id=None, assignment_status="unassigned", assignment_method=None,
                assignment_reason=f"{NOISE}{why}", assigned_at=now, assignment_model=None, assignment_error=None,
                assignment_revision=model.assignment_revision + 1))

        _link_media(db, drafts, segment_ids)

    return {"changed": True, "segments": len(drafts), "open": sum(1 for d in drafts if not d.closed),
            "noise": len(noise)}


def _link_media(db: Session, drafts: list[Draft], segment_ids: list[int]) -> None:
    """Music joins the longest segment it played over."""
    candidates = [(draft, segment_id) for draft, segment_id in zip(drafts, segment_ids) if not draft.short]
    if not candidates:
        return
    low = min(draft.start for draft, _ in candidates)
    high = max(draft.end for draft, _ in candidates)
    spans = db.execute(select(MediaSpanRecord.id, MediaSpanRecord.started_at, MediaSpanRecord.ended_at).where(
        MediaSpanRecord.segment_id.is_(None), MediaSpanRecord.started_at < high, MediaSpanRecord.ended_at > low))
    for span_id, started, ended in spans:
        started, ended = utc(started), utc(ended)
        overlapping = [(draft, segment_id) for draft, segment_id in candidates if draft.start < ended and started < draft.end]
        if overlapping:
            _, segment_id = max(overlapping, key=lambda pair: pair[0].seconds)
            db.execute(update(MediaSpanRecord).where(MediaSpanRecord.id == span_id).values(segment_id=segment_id))
