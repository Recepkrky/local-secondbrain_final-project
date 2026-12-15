"""Writes observations to their source tables: desktop_activities, file_events, media_spans.

Every collector stores through this module, so a record is written once and in one shape:
the stdin/stdout server and the stand-alone file watcher use the add_* functions, and the
Linux AT-SPI collector uses publish(). Browser captures are stored by activity/browser/storage.

Times are stored in UTC: SQLite keeps no UTC offset, so an aware time is converted first.
"""

from datetime import datetime, timezone
import sys
from threading import Lock
from typing import Any
from weakref import WeakSet

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from backend.database.main import (
    DesktopActivity, File, FileEvent, MediaSpanRecord, initialize_database, session,
)
from .model import Activity

# Watcher results worth keeping. "unchanged" is reported for every file at each start,
# and "retry" and "ignored" are transient, so they would only fill the table.
RECORDED_FILE_STATUSES: frozenset[str] = frozenset({"indexed", "moved", "deleted", "failed"})

_initialized: WeakSet = WeakSet()
_init_lock: Lock = Lock()


def utc(value: datetime) -> datetime:
    """An aware time in UTC; a naive time is taken to be UTC already."""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def resolve_file_id(database: Session, path: str | None) -> int | None:
    """The indexed file at this path, if any (e.g. the document a window shows)."""
    if not path:
        return None
    return database.scalar(select(File.id).where(File.path == path))


def link_document(database: Session, file_id: int, path: str) -> None:
    """Point earlier desktop spans of this document at its file, once the file is indexed.

    A document opened right after it was created is recorded before the watcher indexes
    it, so its span is stored without a file_id.
    """
    database.execute(
        update(DesktopActivity)
        .where(DesktopActivity.file_id.is_(None),
               func.json_extract(DesktopActivity.data, "$.document_path") == path)
        .values(file_id=file_id)
    )


def add_focus_span(database: Session, span: Any) -> DesktopActivity:
    """A focus span (activity/desktop/spans.FocusSpan) as a desktop activity."""
    row = DesktopActivity(
        platform=span.platform, application=span.app_name, window_title=span.window_title,
        file_id=resolve_file_id(database, span.document_path), type=span.kind,
        started_at=utc(span.started_at), ended_at=utc(span.ended_at),
        data={"kind": "focus_span", "app_id": span.app_id, "document_path": span.document_path,
              "end_reason": span.end_reason},
    )
    database.add(row)
    return row


def add_media_span(database: Session, span: Any) -> MediaSpanRecord:
    """A media span (activity/desktop/media.MediaSpan)."""
    row = MediaSpanRecord(
        platform=span.platform, application=span.app_name,
        title=span.track.title, artist=span.track.artist,
        started_at=utc(span.started_at), ended_at=utc(span.ended_at),
        data={"app_id": span.app_id, "album": span.track.album, "track_id": span.track.track_id,
              "end_reason": span.end_reason},
    )
    database.add(row)
    return row


def add_file_event(database: Session, info: dict[str, Any]) -> FileEvent | None:
    """A watcher result (fileTrack/pipeline.py) worth keeping; None for the others."""
    status: str | None = info.get("status")
    if status not in RECORDED_FILE_STATUSES:
        return None
    file_id: int | None = info.get("file_id")
    if file_id is not None and database.get(File, file_id) is None:
        file_id = None  # a deleted file's row is gone
    row = FileEvent(
        file_id=file_id, type=status, occurred_at=datetime.now(timezone.utc), path=info["path"],
        old_path=info.get("old_path"),
        data={key: value for key, value in info.items()
              if key not in {"status", "path", "old_path", "file_id"}},
    )
    database.add(row)
    return row


def record_file_event(sessions: Any, info: dict[str, Any]) -> None:
    """Stores a watcher result in its own transaction (the stand-alone watcher)."""
    with sessions.begin() as database:
        add_file_event(database, info)


def insert_activity(database: Session, activity: Activity, **references: Any) -> None:
    """A collector observation, stored in the table of its source (desktop or file)."""
    table = FileEvent if activity.source == "file" else DesktopActivity
    if database.scalar(select(table.id).where(table.capture_id == activity.id)) is not None:
        return
    if activity.source == "desktop":
        platform: str = "linux" if sys.platform.startswith("linux") else sys.platform
        database.add(DesktopActivity(
            capture_id=activity.id, platform=platform, application=activity.application,
            window_title=activity.title, type=activity.event_type,
            started_at=utc(activity.timestamp), data=activity.record(), **references))
    elif activity.source == "file":
        database.add(FileEvent(
            capture_id=activity.id, type=activity.event_type, occurred_at=utc(activity.timestamp),
            path=activity.path or str(activity.payload.get("path", "")), data=activity.record(),
            **references))
    else:
        raise ValueError(f"Unsupported activity source {activity.source!r}; browser captures "
                         "are stored by backend.activity.browser.storage")


def publish(activity: Activity, sessions=session) -> None:
    binding = sessions.kw["bind"]
    with _init_lock:
        if binding not in _initialized:
            initialize_database(binding)
            _initialized.add(binding)
    with sessions.begin() as database:
        insert_activity(database, activity)
