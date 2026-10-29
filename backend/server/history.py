"""File events, focus spans and media spans kept in SQLite; listed newest first."""

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.activity_access.media import MediaSpan
from backend.activity_access.spans import FocusSpan
from backend.database.main import FileEvent, FocusSpanRecord, MediaSpanRecord

# Watcher results worth keeping. "unchanged" is reported for every file at each start,
# and "retry" and "ignored" are transient, so they would only fill the table.
RECORDED_STATUSES: frozenset[str] = frozenset({"indexed", "moved", "deleted", "failed"})

SPAN_FIELDS: tuple[str, ...] = (
    "platform", "app_name", "app_id", "window_title", "document_path",
    "started_at", "ended_at", "duration_seconds", "end_reason", "kind",
)
MEDIA_FIELDS: tuple[str, ...] = (
    "platform", "app_name", "app_id", "title", "artist", "album", "track_id",
    "started_at", "ended_at", "duration_seconds", "end_reason",
)


def local_now() -> str:
    # Local time with its UTC offset, like focus spans: 2026-10-28T18:12:01+03:00.
    return datetime.now().astimezone().isoformat(timespec="seconds")


def file_event_dict(row: FileEvent) -> dict[str, Any]:
    return {
        "id": row.id, "occurred_at": row.occurred_at, "status": row.status, "path": row.path,
        "old_path": row.old_path, "file_id": row.file_id, "error": row.error,
    }


def focus_span_dict(row: FocusSpanRecord) -> dict[str, Any]:
    return {"id": row.id, **{field: getattr(row, field) for field in SPAN_FIELDS}}


def record_file_event(sessions: sessionmaker[Session], info: dict[str, Any]) -> dict[str, Any] | None:
    """Store a watcher result if it is worth keeping; returns the stored event."""
    if info.get("status") not in RECORDED_STATUSES:
        return None
    with sessions.begin() as database:
        row: FileEvent = FileEvent(
            occurred_at=local_now(), status=info["status"], path=info["path"],
            old_path=info.get("old_path"), file_id=info.get("file_id"), error=info.get("error"),
        )
        database.add(row)
        database.flush()
        return file_event_dict(row)


def record_span(sessions: sessionmaker[Session], span: FocusSpan) -> dict[str, Any]:
    data: dict[str, Any] = span.to_dict()
    with sessions.begin() as database:
        row: FocusSpanRecord = FocusSpanRecord(**{field: data[field] for field in SPAN_FIELDS})
        database.add(row)
        database.flush()
        return focus_span_dict(row)


def recent_file_events(sessions: sessionmaker[Session], limit: int) -> list[dict[str, Any]]:
    with sessions() as database:
        rows = database.scalars(select(FileEvent).order_by(FileEvent.id.desc()).limit(limit))
        return [file_event_dict(row) for row in rows]


def recent_spans(sessions: sessionmaker[Session], limit: int) -> list[dict[str, Any]]:
    with sessions() as database:
        rows = database.scalars(select(FocusSpanRecord).order_by(FocusSpanRecord.id.desc()).limit(limit))
        return [focus_span_dict(row) for row in rows]


def media_span_dict(row: MediaSpanRecord) -> dict[str, Any]:
    return {"id": row.id, **{field: getattr(row, field) for field in MEDIA_FIELDS}}


def record_media_span(sessions: sessionmaker[Session], span: MediaSpan) -> dict[str, Any]:
    data: dict[str, Any] = span.to_dict()
    with sessions.begin() as database:
        row: MediaSpanRecord = MediaSpanRecord(**{field: data[field] for field in MEDIA_FIELDS})
        database.add(row)
        database.flush()
        return media_span_dict(row)


def recent_media_spans(sessions: sessionmaker[Session], limit: int) -> list[dict[str, Any]]:
    with sessions() as database:
        rows = database.scalars(select(MediaSpanRecord).order_by(MediaSpanRecord.id.desc()).limit(limit))
        return [media_span_dict(row) for row in rows]
