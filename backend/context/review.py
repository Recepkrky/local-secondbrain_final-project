"""One review pass. Inspect changed evidence, validate limited exceptions, then classify."""
from concurrent.futures import CancelledError
from datetime import datetime, timezone

import numpy as np
from pydantic import Field
from sqlalchemy import func, select, update

from backend.AI.tools import Strict, structured
from backend.database.main import Context, Description, Evidence, MediaSpanRecord, Segment
from .flow import CONTEXT_SCORE, MIN_LEAD, MIN_SCORE, SESSION_GAP, unit
from .pipeline import WRITE_LOCK, TABLES, context_name, evidence, rebuild, sync, vector


class Correction(Strict):
    item: int
    target: int  # 0 keeps the current segment, -1 separates the item
    reason: str = Field(min_length=1, max_length=180)


class Review(Strict):
    changes: list[Correction] = Field(max_length=6)


def inspect(db, rows, excluded=()):
    exceptions = {}
    for row, desc in rows:
        seg = db.get(Segment, row.segment_id)
        if row.weak or seg.assignment_method == "user":
            continue
        own = float(vector(desc) @ np.frombuffer(seg.centroid, dtype=np.float32))
        board = [entry for entry in row.scores if "score" in entry]
        score = board[0]["score"] if board else 0
        close = len(board) > 1 and score - board[1]["score"] < MIN_LEAD
        if not (own < .74 or score >= MIN_SCORE - .08 and
                (close or score < MIN_SCORE + .03 or board[0]["conflict"] or board[0]["centroid"] < .70)):
            continue
        options = {}
        for entry in board[:3]:
            other = db.get(Segment, entry["segment"])
            if (other and other.id not in excluded and other.id != seg.id and other.assignment_method != "user"
                    and other.embedding_model == seg.embedding_model and entry["centroid"] >= .65):
                options[other.id] = other.title[:160] if other.title else ""
        if options or db.scalar(select(Evidence.id).where(Evidence.segment_id == seg.id, Evidence.id != row.id)):
            peers = list(db.scalars(select(Description.text).join(Evidence).where(
                Evidence.segment_id == seg.id, Evidence.id != row.id).order_by(Evidence.id.desc()).limit(2)))
            exceptions[row.id] = dict(item=row.id, title=desc.text[:200], current=seg.title,
                                      peers=[text[:100] for text in peers], alternatives=options)
            if len(exceptions) == 6:
                break
    return exceptions


def apply(db, exception, change, now):
    row = db.get(Evidence, change.item)
    old = db.get(Segment, row.segment_id)
    if not row.dirty or old.assignment_method == "user" or not change.target or old.title != exception["current"]:
        return set()
    if any(db.get(TABLES[t], k).assignment_method == "user" for t,k in row.refs):
        return set()
    if change.target == -1:
        if len(evidence(db, old.id)) < 2:
            return set()
        dest = Segment(started_at=row.started, embedding_model=old.embedding_model, status=old.status)
        db.add(dest)
        db.flush()
    elif change.target in exception["alternatives"]:
        dest = db.get(Segment, change.target)
        if not dest or dest.assignment_method == "user" or (dest.title or "")[:160] != exception["alternatives"][dest.id]:
            return set()
        similarity = float(vector(db.get(Description, row.description)) @ np.frombuffer(dest.centroid, np.float32))
        if similarity < .65:
            return set()
    else:
        return set()
    if row.seconds > 0:
        db.execute(update(MediaSpanRecord).where(MediaSpanRecord.segment_id == old.id,
                   MediaSpanRecord.started_at < row.ended, MediaSpanRecord.ended_at > row.started)
                   .values(segment_id=dest.id))
    row.segment_id = dest.id
    row.scores = [*row.scores, {"review": change.reason, "from": old.id, "to": dest.id}]
    sync(db, row.refs, dest, now, row.scores)
    rebuild(db, dest)
    if not rebuild(db, old):
        db.delete(old)
    db.flush()
    return {old.id, dest.id}


def classify(db, changed, model, now, excluded=()):
    # Read compact, relevant prototypes, never send historical contexts to the model.
    representatives = {}
    resources = {}
    q = (select(Segment).join(Context).where(Context.status != "archived", Segment.embedding_model == model,
         Segment.centroid.is_not(None), Segment.id.not_in(changed.union(excluded)))
         .order_by(Segment.ended_at.desc()).limit(200))
    for seg in db.scalars(q):
        representatives.setdefault(seg.context_id, []).append(np.frombuffer(seg.centroid, np.float32))
        if seg.anchor:
            resources.setdefault(seg.context_id, set()).add(seg.anchor)
    opened = assigned = 0
    for seg in db.scalars(select(Segment).where(Segment.id.in_(changed)).order_by(Segment.started_at)):
        if seg.assignment_method == "user":
            continue
        distinct = db.scalar(select(func.count(Evidence.description.distinct())).where(
            Evidence.segment_id == seg.id, Evidence.weak.is_(False)))
        if not distinct:
            continue
        if seg.context_id:
            # Keep the existing context as a candidate even for its only changed segment.
            current = db.get(Context, seg.context_id)
            if current and current.status != "archived" and seg.context_id not in representatives:
                representatives[seg.context_id] = [np.frombuffer(seg.centroid, np.float32)]
        center = np.frombuffer(seg.centroid, np.float32)
        board = sorted(((float(center @ unit(np.mean(vectors, axis=0))), key)
                        for key, vectors in representatives.items()), reverse=True)
        strong = board and board[0][0] >= CONTEXT_SCORE
        if strong and seg.anchor and seg.anchor.startswith(("folder:", "repo:")):
            known = resources.get(board[0][1], set())
            family = seg.anchor.split(":")[0] + ":"
            if seg.anchor not in known and any(key.startswith(family) for key in known):
                strong = board[0][0] >= .96
        clear = len(board) < 2 or board[0][0] - board[1][0] >= MIN_LEAD
        context_id, method, reason = None, None, "Insufficient or ambiguous evidence"
        if strong and clear:
            context_id, method, reason = board[0][1], "similarity", "Distinct centroid match"
        elif not strong and (seg.active_seconds >= 600 or distinct >= 2):
            name, source = context_name(seg.anchor, seg.title)
            context = Context(name=name, name_source=source, status="provisional")
            db.add(context)
            db.flush()
            context_id, method, reason = context.id, "new", "Provisional goal"
            opened += 1
        if context_id:
            assigned += 1
            representatives.setdefault(context_id, []).append(center)
            if seg.anchor:
                resources.setdefault(context_id, set()).add(seg.anchor)
        seg.context_id, seg.assignment_method, seg.assignment_reason = context_id, method, reason
        seg.assigned_at = now
        seg.assignment_scores = [dict(contextId=k, score=s) for s,k in board[:3]]
        for source in TABLES.values():
            db.execute(update(source).where(source.segment_id == seg.id, source.assignment_method.is_distinct_from("user"))
                       .values(context_id=context_id, assignment_method=method, assignment_reason=reason,
                               assignment_status="assigned" if context_id else "unassigned", assigned_at=now,
                               assignment_revision=source.assignment_revision + 1))
    return dict(segments=len(changed), assigned=assigned, contextsOpened=opened)


def latest_segment(db, model, now, manual):
    # Resuming earlier work advances its end time without changing its ID.
    query = select(Segment.id).where(Segment.embedding_model == model)
    if not manual:
        query = query.where(Segment.ended_at > now - SESSION_GAP)
    return db.scalar(query.order_by(Segment.ended_at.desc(), Segment.id.desc()).limit(1))


def run(sessions, model, job, generate=structured, now=None, *, manual=False):
    now = now or datetime.now(timezone.utc)
    job.check("Inspecting changed segments")
    with sessions() as db:
        latest = latest_segment(db, model, now, manual)
        excluded = {latest} if latest is not None else set()
        rows = db.execute(select(Evidence, Description).join(Description).join(Segment, Evidence.segment_id == Segment.id)
                          .where(Evidence.dirty, Segment.embedding_model == model, Segment.id.not_in(excluded))
                          .order_by(Evidence.id).limit(512)).all()
        pending = {row.id: (row.segment_id, len(row.refs)) for row,_ in rows}
        exceptions = inspect(db, rows, excluded)
    changes, error = [], None
    if exceptions:
        job.check("Reviewing exceptions")
        try:
            result = generate(
                "Check purpose, not shared technology. Distinct resources can support one goal. "
                "Return changes, an array of objects with integer item, integer target (an offered alternative "
                "segment id, -1 to separate unrelated work, 0 to keep), and reason. Omit uncertain corrections.",
                list(exceptions.values()), Review, tokens=420)
            changes = result.changes
        except CancelledError:
            raise
        except (ValueError, RuntimeError, FileNotFoundError) as exc:
            error = str(exc)[:240]
    job.check("Applying validated changes")
    with WRITE_LOCK, sessions.begin() as db:
        # Batches can resume another segment while the model reviews exceptions.
        current = latest_segment(db, model, now, manual)
        if current is not None:
            excluded.add(current)
        db.execute(update(Segment).where(Segment.id.not_in(excluded), Segment.status.in_(("active", "suspended")), Segment.ended_at <= now - SESSION_GAP)
                   .values(status="closed").execution_options(synchronize_session=False))
        dirty = {row.id: row for row in db.scalars(select(Evidence).where(Evidence.id.in_(pending), Evidence.dirty))
                 if row.segment_id not in excluded and pending[row.id] == (row.segment_id, len(row.refs))}
        changed = {r.segment_id for r in dirty.values()}
        corrected = 0
        seen = set()
        for change in changes:
            if change.target not in excluded and change.item in exceptions and change.item in dirty and change.item not in seen:
                seen.add(change.item)
                affected = apply(db, exceptions[change.item], change, now)
                changed.update(affected)
                corrected += bool(affected)
        if corrected:
            latest = db.scalar(select(Evidence.segment_id).order_by(Evidence.id.desc()).limit(1))
            for seg in db.scalars(select(Segment).where(Segment.id.in_(changed))):
                if seg.ended_at.replace(tzinfo=timezone.utc) <= now - SESSION_GAP:
                    seg.status = "closed"
                else:
                    seg.status = "active" if seg.id == latest else "suspended"
        for row in dirty.values():
            row.dirty = bool(error and row.id in exceptions)
        job.check("Classifying corrected segments")
        delayed = set(db.scalars(select(Evidence.segment_id).where(Evidence.dirty, Evidence.segment_id.in_(changed))))
        result = classify(db, changed - delayed, model, now, excluded) if changed else {}
        job.check()
        return dict(deferredLatest=bool(excluded), changed=bool(changed), corrected=corrected, reviewError=error, **result)
