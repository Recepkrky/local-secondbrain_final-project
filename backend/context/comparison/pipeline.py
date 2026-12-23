# Comparison file — Recep baseline at 1ccd7bf. Run against a separate test database only.
"""One run of the context pipeline over the database.

A run reads the rows not yet in a segment and the rows of the open session's segments, builds
segments from them, decides their contexts, reconsiders older unassigned segments, and writes
everything in one transaction. Closed segments keep their decision; the open session's segments are
rebuilt on every run (keeping their ids where they share rows) until the session closes. A user's
decision (assignment_method 'user') is never replaced.
"""
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Any

import numpy as np
from sqlalchemy import and_, delete, not_, or_, select, union, update
from sqlalchemy.orm import Session, sessionmaker

from backend.database.main import (
    BrowserCaptureRecord, BrowserResource, Context, DesktopActivity, FileEvent, MediaSpanRecord, Segment,
)

from .flow import (
    MIN_SEGMENT_SECONDS, SESSION_GAP, TRUSTED, ContextView, Decision, Draft, decide, groups_to_open, sessions_of, threads,
    trusted, verdict,
)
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


def _load(db: Session, now: datetime, model_name: str) -> dict[str, Any]:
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

    contexts = {context_id: ContextView(context_id) for context_id in
                db.scalars(select(Context.id).where(Context.status != "archived"))}
    stable = db.execute(select(Segment.context_id, Segment.centroid, Segment.active_seconds, Segment.anchor,
                               Segment.assignment_method, Segment.decisions)
                        .where(Segment.context_id.is_not(None), Segment.status != "active",
                               Segment.embedding_model == model_name,
                               Segment.assignment_method.in_(TRUSTED | {"similarity"})))
    for context_id, blob, seconds, anchor, method, decisions in stable:
        if context_id in contexts and trusted(method, decisions):
            contexts[context_id].add(from_blob(blob), seconds or 0.0, anchor, (seconds or 0.0) < MIN_SEGMENT_SECONDS)
    # Unassigned closed segments are looked at again, except those the local model found no context for.
    waiting = [row for row in db.execute(
        select(Segment.id, Segment.centroid, Segment.active_seconds, Segment.anchor, Segment.title, Segment.started_at,
               Segment.decisions, Segment.ended_at)
        .where(Segment.context_id.is_(None), Segment.assignment_method.is_(None), Segment.status == "closed",
               Segment.centroid.is_not(None), Segment.embedding_model == model_name)
        .order_by(Segment.started_at)) if verdict(row.decisions) != "none"]
    previous = {row.id: row for row in db.execute(
        select(Segment.id, Segment.context_id, Segment.assignment_method, Segment.assignment_reason)
        .where(Segment.id.in_(active)))} if active else {}
    return dict(rows=Rows(desktop, captures, files, enrich), generic=generic, contexts=contexts,
                waiting=waiting, previous=previous)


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
        ongoing: datetime | None = None, classify_contexts: bool = True,
        defer_latest: bool = False, defer_open: bool = False) -> dict[str, Any]:
    """Process what is new; `ongoing` is the start of a window still in focus (not recorded yet),
    which keeps the last session open."""
    now = utc(now or datetime.now(timezone.utc))
    with WRITE_LOCK:
        with sessions() as db:
            loaded = _load(db, now, model_name)
        built = build_items(loaded["rows"], loaded["generic"])
        from .keywords import enrich
        with sessions.begin() as db:
            enrich(db, built.items, loaded["rows"])
            latest_end = db.scalar(select(Segment.ended_at).order_by(Segment.ended_at.desc()).limit(1))
        latest_end = max(([utc(latest_end)] if latest_end else []) + [item.end for item in built.items], default=None) if defer_latest else None
        contexts: dict[int, ContextView] = loaded["contexts"]
        waiting = loaded["waiting"] if classify_contexts else []
        if defer_latest and latest_end:
            waiting = [row for row in waiting if utc(row.ended_at) != latest_end]
        if not built.items and not built.noise and not waiting:
            return {"changed": False}

        texts = sorted({item.text for item in built.items})
        vectors = dict(zip(texts, np.asarray(encode(texts), dtype=np.float32))) if texts else {}
        for item in built.items:
            item.vec = vectors[item.text]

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

        # Decide in time order, as the segments happened; contexts opened here get temporary ids < 0.
        opened: dict[int, tuple[str | None, str]] = {}

        def open_context(anchor: str | None, title: str) -> int:
            temporary = -(len(opened) + 1)
            opened[temporary] = (anchor, title)
            contexts[temporary] = ContextView(temporary)
            return temporary

        decisions: list[Decision] = []
        for index, draft in enumerate(drafts):
            before = previous.get(reuse.get(index, -1))
            kept = before is not None and before.context_id in contexts
            if kept and before.assignment_method == "user":
                decision = Decision(before.context_id, "user", before.assignment_reason or "moved by you")
            elif not classify_contexts or (defer_latest and draft.end == latest_end) or (defer_open and not draft.closed):
                decision = Decision(before.context_id, before.assignment_method, before.assignment_reason or "") if kept else Decision(None, None, "Awaiting scheduled context review")
            else:
                decision = decide(draft.centroid, draft.anchor, draft.seconds, list(contexts.values()), not draft.short)
                # While its session is open a segment keeps the context it had (it may have opened it).
                if kept and before.assignment_method and (decision.create or (decision.context_id is None and not draft.short)):
                    decision = Decision(before.context_id, before.assignment_method, before.assignment_reason or "")
            if decision.create:
                decision.context_id = open_context(draft.anchor, draft.title)
            if decision.context_id is not None and decision.method in TRUSTED:
                contexts[decision.context_id].add(draft.centroid, draft.seconds, draft.anchor, draft.short)
            decisions.append(decision)

        reconsidered: dict[int, Decision] = {}

        def look_again() -> None:
            """Unassigned closed segments, new or from earlier runs, against the contexts that exist now
            (a segment may come before the context it belongs to was opened)."""
            for index, draft in enumerate(drafts):
                if draft.closed and decisions[index].context_id is None and not (defer_latest and draft.end == latest_end):
                    decision = decide(draft.centroid, draft.anchor, draft.seconds, list(contexts.values()), False)
                    if decision.context_id is not None:
                        decisions[index] = decision
                        if decision.method in TRUSTED:
                            contexts[decision.context_id].add(draft.centroid, draft.seconds, draft.anchor, draft.short)
            for row in waiting:
                if row.id in reconsidered:
                    continue
                centroid = from_blob(row.centroid)
                decision = decide(centroid, row.anchor, row.active_seconds, list(contexts.values()),
                                  row.active_seconds >= 600)
                if decision.create:
                    decision.context_id = open_context(row.anchor, row.title or "")
                if decision.context_id is not None:
                    reconsidered[row.id] = decision
                    if decision.method in TRUSTED:
                        contexts[decision.context_id].add(centroid, row.active_seconds, row.anchor,
                                                          row.active_seconds < MIN_SEGMENT_SECONDS)

        if classify_contexts:
            look_again()
        # Unassigned segments that resemble each other open a context together.
        pool = [(("old", row.id), from_blob(row.centroid), row.anchor, row.active_seconds) for row in waiting
                if row.id not in reconsidered and row.active_seconds >= MIN_SEGMENT_SECONDS]
        pool += [(("new", index), draft.centroid, draft.anchor, draft.seconds) for index, draft in enumerate(drafts)
                 if classify_contexts and draft.closed and not draft.short and decisions[index].context_id is None
                 and not (defer_latest and draft.end == latest_end)]
        info = {key: (centroid, anchor, seconds) for key, centroid, anchor, seconds in pool}
        titles = {("old", row.id): row.title or "" for row in waiting}
        titles.update({("new", index): draft.title for index, draft in enumerate(drafts)})
        groups = groups_to_open(pool) if classify_contexts else []
        for group in groups:
            leader = max(group, key=lambda key: info[key][2])
            context_id = open_context(info[leader][1], titles[leader])
            for key in group:
                centroid, anchor, seconds = info[key]
                contexts[context_id].add(centroid, seconds, anchor, seconds < MIN_SEGMENT_SECONDS)
                decision = Decision(context_id, "new", "opened together with similar segments")
                if key[0] == "old":
                    reconsidered[key[1]] = decision
                else:
                    decisions[key[1]] = decision
        if groups:
            look_again()

        if not drafts and not built.noise and not reconsidered and not opened:
            return {"changed": False}  # the waiting segments still match nothing
        return _write(sessions, now, model_name, built.noise, drafts, decisions, reuse, set(previous),
                      reconsidered, opened)


def _scores(scores: list[dict[str, Any]], real: dict[int, int]) -> list[dict[str, Any]]:
    return [{**score, "contextId": real.get(score["contextId"], score["contextId"])} for score in scores]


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
           drafts: list[Draft], decisions: list[Decision], reuse: dict[int, int], previous: set[int],
           reconsidered: dict[int, Decision], opened: dict[int, tuple[str | None, str]]) -> dict[str, Any]:
    with sessions.begin() as db:
        real: dict[int, int] = {}
        for temporary, (anchor, title) in opened.items():
            name, source = context_name(anchor, title)
            context = Context(name=name, name_source=source, status="provisional", description="",
                              created_at=now, updated_at=now)
            db.add(context)
            db.flush()
            real[temporary] = context.id
        resolve = lambda context_id: None if context_id is None else real.get(context_id, context_id)

        stale = previous - set(reuse.values())
        if stale:  # open-session segments that no longer exist; their rows are written below
            db.execute(delete(Segment).where(Segment.id.in_(stale)))

        segment_ids: list[int] = []
        for index, (draft, decision) in enumerate(zip(drafts, decisions)):
            context_id = resolve(decision.context_id)
            method = decision.method if context_id is not None else None
            values = dict(
                context_id=context_id, started_at=draft.start, ended_at=draft.end,
                status="closed" if draft.closed else "active", title=draft.title[:300], anchor=draft.anchor,
                active_seconds=round(draft.seconds, 1), centroid=to_blob(draft.centroid), embedding_model=model_name,
                assignment_method=method, assignment_reason=decision.reason,
                assignment_scores=_scores(decision.scores, real), assigned_at=now)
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

        for segment_id, decision in reconsidered.items():
            context_id = resolve(decision.context_id)
            db.execute(update(Segment).where(Segment.id == segment_id).values(
                context_id=context_id, assignment_method=decision.method, assignment_reason=decision.reason,
                assignment_scores=_scores(decision.scores, real), assigned_at=now))
            _assign_rows(db, [(model, model.segment_id == segment_id) for model in TABLES.values()],
                         segment_id, context_id, decision.method, decision.reason, now, model_name)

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

        # Provisional contexts nobody uses any more (their open-session segment changed its mind).
        used = union(*(select(model.context_id).where(model.context_id.is_not(None)) for model in (Segment, *TABLES.values())))
        removed = db.execute(update(Context).where(
            Context.status == "provisional", Context.name_source != "user", Context.id.not_in(used)).values(status="archived")).rowcount

    assigned = sum(1 for decision in decisions if decision.context_id is not None)
    return {"changed": True, "segments": len(drafts), "open": sum(1 for d in drafts if not d.closed),
            "assigned": assigned, "unassigned": len(drafts) - assigned, "reconsidered": len(reconsidered),
            "contextsOpened": len(opened), "contextsRemoved": removed or 0, "noise": len(noise)}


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
