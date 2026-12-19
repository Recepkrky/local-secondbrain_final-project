"""Take a bounded snapshot of durable source rows, embed once, then atomically assign it."""
from datetime import datetime, timezone
from hashlib import sha256
from threading import Lock

import numpy as np
from sqlalchemy import select, update, or_

from backend.database.main import (BrowserCaptureRecord, BrowserResource, DesktopActivity,
                                   Description, Evidence, FileEvent, MediaSpanRecord, Segment)
from .flow import Candidate, SESSION_GAP, match, rank, unit
from .items import Rows, build_items, utc

TABLES = {"desktop_activities": DesktopActivity, "browser_captures": BrowserCaptureRecord, "file_events": FileEvent}
WRITE_LOCK = Lock()
BATCH_LOCK = Lock()
MAX_BATCH = 32


def context_name(anchor, title):
    if anchor and anchor.startswith(("folder:", "repo:")):
        return anchor.split(":", 1)[1][:60], "anchor"
    return title[:60], "title"


def pending(model):
    return (model.segment_id.is_(None) & model.context_id.is_(None)
            & or_(model.assignment_method.is_(None), model.assignment_method != "user")
            & or_(model.assignment_status == "pending", model.assignment_reason.like("noise: shorter%"),
                  model.assignment_reason.in_(["noise: Core's own window", "noise: system or player window",
                                               "noise: title says nothing about the work"])))


def snapshot(db, limit=MAX_BATCH):
    # Source IDs and payloads are committed before a collector acknowledges receipt.
    # No cursor advances on failure. Materialization detaches processing from writes.
    pool = []
    for table, model in TABLES.items():
        moment = model.started_at if model is DesktopActivity else model.occurred_at
        q = select(model.id, moment).where(pending(model)).order_by(moment, model.id).limit(limit)
        pool.extend((at, table, key) for key, at in db.execute(q))
    return tuple(sorted(pool)[:limit])


def read_rows(db, batch):
    ids = {table: [key for _, name, key in batch if name == table] for table in TABLES}
    def rows(query):
        return [dict(r) for r in db.execute(query).mappings()]
    browser = BrowserCaptureRecord
    return Rows(
        rows(select(DesktopActivity.__table__).where(DesktopActivity.id.in_(ids["desktop_activities"]))),
        rows(select(browser.id, browser.resource_id, browser.occurred_at, browser.data, BrowserResource.adapter,
                    BrowserResource.url, BrowserResource.type, BrowserResource.title)
             .join(BrowserResource, BrowserResource.id == browser.resource_id)
             .where(browser.id.in_(ids["browser_captures"]))),
        rows(select(FileEvent.__table__).where(FileEvent.id.in_(ids["file_events"]))))


def vector(description):
    return np.frombuffer(description.vector, dtype=np.float32)


def evidence(db, segment_id):
    return list(db.execute(select(Evidence, Description).join(Description)
                           .where(Evidence.segment_id == segment_id).order_by(Evidence.id)))


def rebuild(db, segment):
    rows = evidence(db, segment.id)
    if not rows:
        return False
    topical = [(r,d) for r,d in rows if not r.weak] or rows
    # Repeated visits keep all their times without giving repeated content extra votes.
    unique = {r.description: vector(d) for r, d in topical}
    segment.centroid = unit(np.mean(list(unique.values()), axis=0)).tobytes()
    segment.started_at = min(utc(r.started) for r,_ in rows)
    segment.ended_at = max(utc(r.ended) for r,_ in rows)
    segment.active_seconds = sum(r.seconds for r,_ in rows)
    primary, description = max(topical, key=lambda pair: pair[0].seconds)
    segment.title = description.text[:300]
    segment.anchor = next((r for r in primary.resources if r.startswith(("repo:", "folder:", "doc:"))), None)
    return True


def extend(db, segment, item, desc, occurrence, aggregates):
    """Update times incrementally and load distinct older vectors at most once per batch."""
    segment.started_at = min(utc(segment.started_at), item.start)
    segment.ended_at = max(utc(segment.ended_at or item.end), item.end)
    segment.active_seconds += item.seconds
    if segment.id not in aggregates:
        # The new occurrence is not in the session yet. A coalesced one is already present.
        criteria = [Evidence.segment_id == segment.id, Evidence.weak == item.weak]
        descriptions = select(Evidence.description).where(*criteria)
        vectors = {d.key: vector(d) for d in db.scalars(select(Description).where(
            Description.key.in_(descriptions)))}
        longest = db.scalar(select(Evidence.seconds).where(*criteria)
                            .order_by(Evidence.seconds.desc()).limit(1))
        aggregates[segment.id] = [vectors, -1 if longest is None else longest]
    vectors, longest = aggregates[segment.id]
    if desc.key not in vectors:
        vectors[desc.key] = vector(desc)
        segment.centroid = unit(np.mean(list(vectors.values()), axis=0)).tobytes()
    if occurrence.seconds > longest:
        aggregates[segment.id][1] = occurrence.seconds
        segment.title = desc.text[:300]
        segment.anchor = next((r for r in occurrence.resources if r.startswith(("repo:", "folder:", "doc:"))), None)


def candidates(db, item, model):
    q = (select(Segment).where(Segment.embedding_model == model, Segment.centroid.is_not(None),
                               Segment.started_at <= item.end,
                               select(Evidence.id).where(Evidence.segment_id == Segment.id, Evidence.weak.is_(False)).exists())
         .order_by(Segment.ended_at.desc(), Segment.id.desc()).limit(5))
    result = []
    for seg in db.scalars(q):
        reps = db.execute(select(Description.vector, Evidence.resources).join(Evidence)
                          .where(Evidence.segment_id == seg.id, Evidence.weak.is_(False))
                          .order_by(Evidence.id.desc()).limit(24)).all()
        result.append(Candidate(seg.id, np.frombuffer(seg.centroid, dtype=np.float32),
                                np.array([np.frombuffer(blob, dtype=np.float32) for blob,_ in reps]),
                                set().union(*(set(resources) for _,resources in reps)),
                                (item.start - utc(seg.ended_at)).total_seconds()))
    return result


def sync(db, refs, segment, now, scores=None):
    for table, key in refs:
        row = db.get(TABLES[table], key)
        if row.assignment_method == "user":
            continue
        row.segment_id, row.context_id = segment.id, segment.context_id
        row.assignment_status = "assigned" if segment.context_id else "unassigned"
        row.assignment_method = segment.assignment_method
        row.assignment_reason = segment.assignment_reason
        row.assignment_model = segment.embedding_model
        row.assigned_at = now
        row.assignment_revision += 1
        if scores is not None:
            row.assignment_scores = scores


def attach(db, item, desc, model, now, aggregates):
    table, key = item.refs[0]
    row = db.get(TABLES[table], key)
    if row.assignment_method == "user" or row.segment_id or row.context_id:
        return
    previous = db.scalar(select(Evidence).order_by(Evidence.id.desc()).limit(1))
    if (previous and previous.identity == item.identity and item.source != "file"
            and db.get(Segment, previous.segment_id).embedding_model == model
            and 0 <= (item.start - utc(previous.ended)).total_seconds() <= 1
            and (item.kind == "span" or item.source == "browser" and row.data.get("mainType") == "item")):
        segment = db.get(Segment, previous.segment_id)
        occurrence = previous
        previous.refs = previous.refs + item.refs
        previous.ended = item.end
        previous.seconds += item.seconds
        previous.dirty = True
        scores = previous.scores
    else:
        board = rank(vector(desc), item.anchors, candidates(db, item, model))
        selected = match(board, item.weak)
        segment = db.get(Segment, selected) if selected else None
        if segment is None:
            segment = Segment(started_at=item.start, embedding_model=model, assignment_reason="provisional")
            db.add(segment)
            db.flush()
        scores = board
        occurrence = Evidence(segment_id=segment.id, description=desc.key, refs=item.refs, scores=board,
                              resources=sorted(item.anchors), identity=item.identity, weak=item.weak,
                              started=item.start, ended=item.end, seconds=item.seconds)
    with db.no_autoflush:
        extend(db, segment, item, desc, occurrence, aggregates)
    db.add(occurrence)
    if previous and previous.segment_id != segment.id:
        prior = db.get(Segment, previous.segment_id)
        if prior.status == "active":
            prior.status = "suspended"
    segment.status = "active"
    sync(db, item.refs, segment, now, scores)
    if item.kind == "span":
        db.execute(update(MediaSpanRecord).where(MediaSpanRecord.segment_id.is_(None),
                   MediaSpanRecord.started_at < item.end, MediaSpanRecord.ended_at > item.start)
                   .values(segment_id=segment.id))


def run(sessions, encode, model_name, *, now=None, ongoing=None, limit=MAX_BATCH):
    now = utc(now or datetime.now(timezone.utc))
    with BATCH_LOCK:
        with sessions() as db:
            batch = snapshot(db, limit)
            if not batch:
                return {"changed": False, "count": 0}
            rows = read_rows(db, batch)
            built = build_items(rows)
        from .keywords import enrich
        with sessions.begin() as db:
            enrich(db, built.items, rows)
            keys = {item.text: sha256((model_name + "\0" + item.text).encode()).hexdigest()
                    for item in built.items}
            cached = set(db.scalars(select(Description.key).where(Description.key.in_(keys.values()))))
        missing = [text for text,key in keys.items() if key not in cached]
        vectors = encode(missing) if missing else []
        with WRITE_LOCK, sessions.begin() as db:
            for text, vec in zip(missing, vectors, strict=True):
                db.add(Description(key=keys[text], text=text, vector=unit(vec).tobytes()))
            db.flush()
            for (table,key), why in built.noise.items():
                row = db.get(TABLES[table], key)
                row.assignment_reason, row.assignment_status = "noise: " + why, "unassigned"
            aggregates = {}
            for item in built.items:
                attach(db, item, db.get(Description, keys[item.text]), model_name, now, aggregates)
            cutoff = min(now, utc(ongoing)) if ongoing else now
            db.execute(update(Segment).where(Segment.status.in_(("active", "suspended")),
                       Segment.ended_at <= cutoff - SESSION_GAP).values(status="closed")
                       .execution_options(synchronize_session=False))
        return {"changed": True, "count": len(batch), "noise": len(built.noise)}
