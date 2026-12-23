"""What the desktop app lists, and the user's edits: rename, confirm, merge, move a segment.

Every edit is a user decision: segments it touches get assignment_method 'user', which later runs
never replace, and names the user gives get name_source 'user'.
"""
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from backend.database.main import (
    BrowserCaptureRecord, BrowserResource, Context, DesktopActivity, FileEvent, MediaSpanRecord, Segment,
)
from backend.server.history import local_time

from .flow import MIN_SEGMENT_SECONDS
from .items import Rows, build_items, utc
from .pipeline import TABLES, WRITE_LOCK, context_name

MAX_NAME = 120
TOP_ITEMS = 6


class EditError(ValueError):
    """An edit that cannot be made (unknown id, empty name); the message is for the user."""


def list_contexts(sessions: sessionmaker[Session]) -> dict[str, Any]:
    with sessions() as db:
        contexts = list(db.scalars(select(Context).where(Context.status != "archived")))
        segments = db.execute(select(Segment.context_id, Segment.started_at, Segment.ended_at, Segment.active_seconds,
                                     Segment.anchor, Segment.status).where(Segment.context_id.is_not(None),
                                     or_(Segment.embedding_model.is_(None), Segment.embedding_model.not_like("legacy:%"))))
        per: dict[int, dict[str, Any]] = defaultdict(lambda: {"segments": 0, "seconds": 0.0, "first": None, "last": None,
                                                              "days": set(), "anchors": set(), "open": False})
        for context_id, started, ended, seconds, anchor, status in segments:
            entry = per[context_id]
            started, ended = utc(started), utc(ended or started)
            entry["segments"] += 1
            entry["seconds"] += seconds or 0.0
            entry["first"] = started if entry["first"] is None else min(entry["first"], started)
            entry["last"] = ended if entry["last"] is None else max(entry["last"], ended)
            entry["days"].add(started.astimezone().date())
            entry["open"] = entry["open"] or status == "active"
            if anchor and (seconds or 0) >= MIN_SEGMENT_SECONDS:
                entry["anchors"].add(anchor)
        waiting = db.execute(select(func.count(), func.coalesce(func.sum(Segment.active_seconds), 0.0)).where(
            Segment.context_id.is_(None),
            or_(Segment.embedding_model.is_(None), Segment.embedding_model.not_like("legacy:%")))).one()
        rows = []
        for context in contexts:
            entry = per[context.id]
            if not entry["segments"] and context.name_source != "user":
                continue
            rows.append({
                "id": context.id, "name": context.name, "nameSource": context.name_source, "status": context.status,
                "description": context.description, "segments": entry["segments"], "seconds": round(entry["seconds"]),
                "days": len(entry["days"]), "firstAt": local_time(entry["first"]), "lastAt": local_time(entry["last"]),
                "anchors": sorted(entry["anchors"]), "inProgress": entry["open"],
            })
        rows.sort(key=lambda row: row["lastAt"] or "", reverse=True)
        return {"contexts": rows, "unassigned": {"segments": waiting[0], "seconds": round(waiting[1])}}


def list_segments(sessions: sessionmaker[Session], context_id: int | None, limit: int) -> list[dict[str, Any]]:
    """A context's segments, newest first; with context_id None the unassigned ones."""
    with sessions() as db:
        query = select(Segment).where(or_(Segment.embedding_model.is_(None), Segment.embedding_model.not_like("legacy:%"))).order_by(Segment.started_at.desc()).limit(limit)
        if context_id is None:
            query = query.where(Segment.context_id.is_(None))
        else:
            if db.get(Context, context_id) is None:
                raise EditError(f"no context {context_id}")
            query = query.where(Segment.context_id == context_id)
        segments = list(db.scalars(query))
        items = _items(db, [segment.id for segment in segments])
        music: dict[int, list[str]] = defaultdict(list)
        for segment_id, title, artist in db.execute(
                select(MediaSpanRecord.segment_id, MediaSpanRecord.title, MediaSpanRecord.artist)
                .where(MediaSpanRecord.segment_id.in_([segment.id for segment in segments]))
                .order_by(MediaSpanRecord.started_at)):
            track = " · ".join(part for part in (title, artist) if part)
            if track and track not in music[segment_id]:
                music[segment_id].append(track)
        return [{
            "id": segment.id, "contextId": segment.context_id, "title": segment.title,
            "status": segment.status, "startedAt": local_time(segment.started_at), "endedAt": local_time(segment.ended_at),
            "seconds": round(segment.active_seconds), "anchor": segment.anchor,
            "assignment": {"method": segment.assignment_method, "reason": segment.assignment_reason},
            "items": items.get(segment.id, []), "music": music.get(segment.id, []),
        } for segment in segments]


def _source_items(db: Session, segment_ids: list[int]):
    """Reconstruct source refs together so a browser capture stays with its window."""
    if not segment_ids:
        return [], {}
    owner: dict[tuple[str, Any], int] = {}
    desktop = []
    for row in db.execute(select(DesktopActivity.id, DesktopActivity.application, DesktopActivity.window_title,
                                 DesktopActivity.type, DesktopActivity.started_at, DesktopActivity.ended_at, DesktopActivity.data,
                                 DesktopActivity.segment_id).where(DesktopActivity.segment_id.in_(segment_ids))):
        desktop.append(dict(row._mapping))
        owner[("desktop_activities", row.id)] = row.segment_id
    captures = []
    for row in db.execute(select(BrowserCaptureRecord.id, BrowserCaptureRecord.occurred_at, BrowserResource.adapter,
                                 BrowserResource.type, BrowserResource.title, BrowserCaptureRecord.data,
                                 BrowserCaptureRecord.segment_id)
                          .join(BrowserResource, BrowserResource.id == BrowserCaptureRecord.resource_id)
                          .where(BrowserCaptureRecord.segment_id.in_(segment_ids))):
        captures.append(dict(row._mapping))
        owner[("browser_captures", row.id)] = row.segment_id
    files = []
    for row in db.execute(select(FileEvent.id, FileEvent.type, FileEvent.path, FileEvent.occurred_at, FileEvent.segment_id)
                          .where(FileEvent.segment_id.in_(segment_ids))):
        files.append(dict(row._mapping))
        owner[("file_events", row.id)] = row.segment_id
    rows = Rows(desktop, captures, files)
    built = build_items(rows)
    from .keywords import enrich
    enrich(db, built.items, rows, persist=False)
    return built.items, owner


def _items(db: Session, segment_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    if not segment_ids:
        return {}
    items, owner = _source_items(db, segment_ids)
    totals: dict[int, dict[tuple[str, str], float]] = defaultdict(lambda: defaultdict(float))
    for item in items:
        segment_id = owner.get(item.refs[0])
        if segment_id is not None:
            totals[segment_id][(item.text, item.label)] += item.seconds
    return {segment_id: [{"text": text, "label": label, "seconds": round(seconds)}
                         for (text, label), seconds in sorted(texts.items(), key=lambda pair: -pair[1])[:TOP_ITEMS]]
            for segment_id, texts in totals.items()}


def _context(db: Session, context_id: Any) -> Context:
    context = db.get(Context, context_id) if isinstance(context_id, int) and not isinstance(context_id, bool) else None
    if context is None or context.status == "archived":
        raise EditError(f"no context {context_id}")
    return context


def _move(db: Session, segment_ids: list[int], context_id: int, reason: str, now: datetime) -> None:
    if not segment_ids:
        return
    db.execute(update(Segment).where(Segment.id.in_(segment_ids)).values(
        context_id=context_id, status="closed", assignment_method="user", assignment_reason=reason, assigned_at=now))
    for model in TABLES.values():
        db.execute(update(model).where(model.segment_id.in_(segment_ids)).values(
            context_id=context_id, assignment_status="assigned", assignment_method="user", assignment_reason=reason,
            assigned_at=now, assignment_revision=model.assignment_revision + 1))


def rename_context(sessions: sessionmaker[Session], context_id: Any, name: Any) -> dict[str, Any]:
    name = " ".join(str(name or "").split())
    if not name or len(name) > MAX_NAME:
        raise EditError(f"a name needs 1 to {MAX_NAME} characters")
    with WRITE_LOCK, sessions.begin() as db:
        context = _context(db, context_id)
        context.name, context.name_source, context.updated_at = name, "user", datetime.now(timezone.utc)
        return {"id": context.id, "name": context.name}


def confirm_context(sessions: sessionmaker[Session], context_id: Any) -> dict[str, Any]:
    with WRITE_LOCK, sessions.begin() as db:
        context = _context(db, context_id)
        context.status, context.updated_at = "active", datetime.now(timezone.utc)
        return {"id": context.id, "status": context.status}


def merge_contexts(sessions: sessionmaker[Session], context_id: Any, into: Any) -> dict[str, Any]:
    """Move every segment of `context_id` into `into` and remove `context_id`."""
    if context_id == into:
        raise EditError("a context cannot be merged into itself")
    now = datetime.now(timezone.utc)
    with WRITE_LOCK, sessions.begin() as db:
        source, target = _context(db, context_id), _context(db, into)
        segment_ids = list(db.scalars(select(Segment.id).where(Segment.context_id == source.id)))
        _move(db, segment_ids, target.id, f"merged from {source.name}", now)
        for model in TABLES.values():  # rows assigned without a segment (the earlier classifier)
            db.execute(update(model).where(model.context_id == source.id).values(context_id=target.id))
        target.updated_at = now
        db.delete(source)
        return {"id": target.id, "moved": len(segment_ids)}


def move_segment(sessions: sessionmaker[Session], segment_id: Any, context_id: Any) -> dict[str, Any]:
    """Move a segment to a context, or with context_id None to a new context of its own."""
    now = datetime.now(timezone.utc)
    with WRITE_LOCK, sessions.begin() as db:
        segment = db.get(Segment, segment_id) if isinstance(segment_id, int) and not isinstance(segment_id, bool) else None
        if segment is None:
            raise EditError(f"no segment {segment_id}")
        if context_id is None:
            name, _ = context_name(None, segment.title or "New context")
            context = Context(name=name, name_source="user", status="active", description="", created_at=now, updated_at=now)
            db.add(context)
            db.flush()
        else:
            context = _context(db, context_id)
        _move(db, [segment.id], context.id, "moved by you", now)
        return {"id": segment.id, "contextId": context.id}


def save_goal(sessions, context_id, name, description):
    if not isinstance(description, str) or len(description) > 500:
        raise EditError("Use up to 500 characters for the description")
    with WRITE_LOCK, sessions.begin() as db:
        if context_id is None:
            name = " ".join(name.split()) if isinstance(name, str) else ""
            if not name or len(name) > MAX_NAME:
                raise EditError(f"Use 1 to {MAX_NAME} characters for the name")
            if any(n.casefold() == name.casefold() for n in db.scalars(
                    select(Context.name).where(Context.status != "archived"))):
                raise EditError("That context already exists")
            goal = Context(name=name, name_source="user", status="active")
            db.add(goal)
        else:
            goal = _context(db, context_id)
        goal.description = description.strip()
        goal.updated_at = datetime.now(timezone.utc)
        db.flush()
        return {"id": goal.id}


def delete_goal(sessions, context_id):
    from backend.database.main import Summary
    from .review import REVIEWER
    with WRITE_LOCK, sessions.begin() as db:
        goal = _context(db, context_id)
        now = datetime.now(timezone.utc)
        for row in db.scalars(select(Segment).where(Segment.context_id == context_id)):
            row.context_id = row.assignment_method = None
            row.assignment_reason = "Context deleted by user"
            row.assigned_at = now
            row.assignment_scores = []
            row.decisions = [*row.decisions, dict(by=REVIEWER, verdict="user_removed")]
        for source in TABLES.values():
            db.execute(update(source).where(source.context_id == context_id).values(
                context_id=None, assignment_method=None, assignment_status="unassigned",
                assigned_at=now, assignment_reason="Context deleted by user",
                assignment_revision=source.assignment_revision + 1))
        db.query(Summary).filter_by(scope="context", ref_id=context_id).delete()
        db.delete(goal)
        return {"id": context_id}
