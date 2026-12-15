"""File events, focus spans and media spans for the protocol; listed newest first.

Rows are written by backend/activity/intake.py into file_events, desktop_activities and
media_spans. The protocol keeps its field names (app_name, kind, status, ...) and reports
times in local time with the UTC offset; the database stores them in UTC.
"""

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.activity.desktop.media import MediaSpan
from backend.activity.desktop.spans import FocusSpan
from backend.activity.intake import add_file_event, add_focus_span, add_media_span
from backend.database.main import DesktopActivity, FileEvent, MediaSpanRecord


def local_time(value: datetime | None) -> str | None:
    """A stored (UTC) time as local time with its offset: 2026-10-28T18:12:01+03:00."""
    if value is None:
        return None
    aware: datetime = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
    return aware.astimezone().isoformat(timespec="seconds")


def duration(started_at: datetime, ended_at: datetime | None) -> int | None:
    return None if ended_at is None else round((ended_at - started_at).total_seconds())


def file_event_dict(row: FileEvent) -> dict[str, Any]:
    return {
        "id": row.id, "occurred_at": local_time(row.occurred_at), "status": row.type, "path": row.path,
        "old_path": row.old_path, "file_id": row.file_id, "error": (row.data or {}).get("error"),
    }


def focus_span_dict(row: DesktopActivity) -> dict[str, Any]:
    data: dict[str, Any] = row.data or {}
    return {
        "id": row.id, "platform": row.platform, "app_name": row.application, "app_id": data.get("app_id"),
        "window_title": row.window_title, "document_path": data.get("document_path"),
        "file_id": row.file_id, "started_at": local_time(row.started_at), "ended_at": local_time(row.ended_at),
        "duration_seconds": duration(row.started_at, row.ended_at), "end_reason": data.get("end_reason"),
        "kind": row.type,
    }


def media_span_dict(row: MediaSpanRecord) -> dict[str, Any]:
    data: dict[str, Any] = row.data or {}
    return {
        "id": row.id, "platform": row.platform, "app_name": row.application, "app_id": data.get("app_id"),
        "title": row.title, "artist": row.artist, "album": data.get("album"), "track_id": data.get("track_id"),
        "started_at": local_time(row.started_at), "ended_at": local_time(row.ended_at),
        "duration_seconds": duration(row.started_at, row.ended_at), "end_reason": data.get("end_reason"),
    }


def record_file_event(sessions: sessionmaker[Session], info: dict[str, Any]) -> dict[str, Any] | None:
    """Store a watcher result if it is worth keeping; returns the stored event."""
    with sessions.begin() as database:
        row: FileEvent | None = add_file_event(database, info)
        if row is None:
            return None
        database.flush()
        return file_event_dict(row)


def record_span(sessions: sessionmaker[Session], span: FocusSpan) -> dict[str, Any]:
    with sessions.begin() as database:
        row: DesktopActivity = add_focus_span(database, span)
        database.flush()
        return focus_span_dict(row)


def record_media_span(sessions: sessionmaker[Session], span: MediaSpan) -> dict[str, Any]:
    with sessions.begin() as database:
        row: MediaSpanRecord = add_media_span(database, span)
        database.flush()
        return media_span_dict(row)


def recent_file_events(sessions: sessionmaker[Session], limit: int) -> list[dict[str, Any]]:
    with sessions() as database:
        rows = database.scalars(select(FileEvent).order_by(FileEvent.id.desc()).limit(limit))
        return [file_event_dict(row) for row in rows]


def recent_spans(sessions: sessionmaker[Session], limit: int) -> list[dict[str, Any]]:
    """Focus spans only; point events from the Linux collector are not spans."""
    with sessions() as database:
        rows = database.scalars(
            select(DesktopActivity).where(DesktopActivity.type.in_(("active", "idle")))
            .order_by(DesktopActivity.id.desc()).limit(limit)
        )
        return [focus_span_dict(row) for row in rows]


def recent_media_spans(sessions: sessionmaker[Session], limit: int) -> list[dict[str, Any]]:
    with sessions() as database:
        rows = database.scalars(select(MediaSpanRecord).order_by(MediaSpanRecord.id.desc()).limit(limit))
        return [media_span_dict(row) for row in rows]
