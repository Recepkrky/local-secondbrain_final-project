from pathlib import Path
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4
import sqlite3

import sqlalchemy as alchemy
from sqlalchemy.orm import Mapped, Session, sessionmaker, mapped_column, declarative_base

DATABASE_PATH: Path = Path(__file__).resolve().parents[2] / "my_database.db"
engine: alchemy.Engine = alchemy.create_engine(f"sqlite:///{DATABASE_PATH}")

session: sessionmaker[Session] = sessionmaker(bind=engine)

@alchemy.event.listens_for(alchemy.Engine, "connect")
def enable_sqlite_foreign_keys(connection: Any, record: Any) -> None:
    if isinstance(connection, sqlite3.Connection):
        connection.execute("PRAGMA foreign_keys=ON")


Base = declarative_base()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Project(Base):
    __tablename__: str = "projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(alchemy.String)
    root_path: Mapped[str] = mapped_column(alchemy.String, unique=True)


class File(Base):
    __tablename__: str = "files"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    path: Mapped[str] = mapped_column(alchemy.String, unique=True)
    hash: Mapped[str] = mapped_column(alchemy.String)
    project_id: Mapped[int | None] = mapped_column(alchemy.ForeignKey("projects.id"), nullable=True)

    index_status: Mapped[str] = mapped_column(alchemy.String, default="pending")
    last_error: Mapped[str | None] = mapped_column(alchemy.String, nullable=True)


class Chunk(Base):
    __tablename__: str = "chunks"
    __table_args__ = (
        alchemy.UniqueConstraint("file_id", "chunk_index"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    file_id: Mapped[int] = mapped_column(alchemy.ForeignKey("files.id"))
    chunk_index: Mapped[int] = mapped_column(alchemy.Integer)
    page: Mapped[int | None] = mapped_column(nullable=True)
    heading: Mapped[str | None] = mapped_column(nullable=True)
    section_index: Mapped[int | None] = mapped_column(nullable=True)
    start_char: Mapped[int | None] = mapped_column(nullable=True)
    end_char: Mapped[int | None] = mapped_column(nullable=True)


class Link(Base):
    __tablename__: str = "links"

    source_id: Mapped[int] = mapped_column(
        alchemy.ForeignKey("files.id"), primary_key=True
    )
    target_id: Mapped[int] = mapped_column(
        alchemy.ForeignKey("files.id"), primary_key=True
    )


    # Pre-existing edges count as explicit decisions.
    decision: Mapped[str] = mapped_column(default="accepted", server_default="accepted")
    explanation: Mapped[str | None]
    source_hash: Mapped[str | None]
    target_hash: Mapped[str | None]
    source_chunk: Mapped[int | None]
    target_chunk: Mapped[int | None]


class LinkRequest(Base):
    __tablename__ = "link_requests"
    file_id: Mapped[int] = mapped_column(alchemy.ForeignKey("files.id", ondelete="CASCADE"), primary_key=True)
    digest: Mapped[str]


class RuntimeState(Base):
    __tablename__ = "runtime_state"
    key: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[Any] = mapped_column(alchemy.JSON)


class Recap(Base):
    __tablename__ = "recaps"
    id: Mapped[int] = mapped_column(primary_key=True)
    fingerprint: Mapped[str] = mapped_column(unique=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    text: Mapped[str]
    sources: Mapped[list] = mapped_column(alchemy.JSON)


class Description(Base):
    __tablename__ = "descriptions"
    key: Mapped[str] = mapped_column(primary_key=True)
    text: Mapped[str]
    vector: Mapped[bytes]


class Evidence(Base):
    """One consolidated observation, with all original source row references."""
    __tablename__ = "evidence"
    id: Mapped[int] = mapped_column(primary_key=True)
    segment_id: Mapped[int] = mapped_column(alchemy.ForeignKey("segments.id"), index=True)
    description: Mapped[str] = mapped_column(alchemy.ForeignKey("descriptions.key"))
    refs: Mapped[list] = mapped_column(alchemy.JSON)
    resources: Mapped[list] = mapped_column(alchemy.JSON)
    identity: Mapped[str]
    started: Mapped[datetime]
    ended: Mapped[datetime]
    seconds: Mapped[float]
    scores: Mapped[list] = mapped_column(alchemy.JSON)
    weak: Mapped[bool] = mapped_column(default=False)
    dirty: Mapped[bool] = mapped_column(default=True, index=True)


class BrowserResource(Base):
    __tablename__: str = "browser_resources"
    __table_args__ = (alchemy.CheckConstraint("main_type IN ('item', 'event')"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    identity_key: Mapped[str] = mapped_column(unique=True)
    event_id: Mapped[str] = mapped_column(unique=True)
    item_id: Mapped[str | None] = mapped_column(index=True, nullable=True)
    schema_version: Mapped[int] = mapped_column(default=1)
    main_type: Mapped[str]
    adapter: Mapped[str]
    type: Mapped[str]
    occurred_at: Mapped[datetime] = mapped_column(alchemy.DateTime(timezone=True))
    url: Mapped[str]
    title: Mapped[str]
    data: Mapped[dict[str, Any]] = mapped_column(alchemy.JSON)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)


class Context(Base):
    """A long-running goal or interest. The context pipeline opens contexts as `provisional`; the user
    confirms (`active`), renames, merges, or archives them."""
    __tablename__: str = "contexts"
    __table_args__ = (
        alchemy.CheckConstraint("status IN ('provisional','active','archived')"),
        alchemy.CheckConstraint("name_source IN ('anchor','title','model','user')"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    # Who chose the name: a project folder/repository ('anchor'), the most used title ('title'), the
    # language model ('model'), or the user. Only the user's name is never replaced automatically.
    name_source: Mapped[str] = mapped_column(default="user", server_default="user")
    description: Mapped[str] = mapped_column(default="")
    working_summary: Mapped[str | None] = mapped_column(nullable=True)
    status: Mapped[str] = mapped_column(default="active", server_default="active")
    project_id: Mapped[int | None] = mapped_column(alchemy.ForeignKey("projects.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)


class Segment(Base):
    """One thread of related activity, possibly interrupted and resumed. Desktop activities, browser captures, and file
    events point to their segment and take their context through it; a segment without a context is
    unassigned and is reconsidered on later runs."""
    __tablename__ = "segments"
    __table_args__ = (
        alchemy.CheckConstraint("status IN ('active','suspended','closed')"),
        alchemy.CheckConstraint("ended_at IS NULL OR ended_at >= started_at"),
        alchemy.CheckConstraint("active_seconds >= 0"),
        alchemy.CheckConstraint("assignment_method IS NULL OR assignment_method IN ('rule','similarity','new','user')"),
        alchemy.CheckConstraint("assignment_method IS NULL OR context_id IS NOT NULL"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    context_id: Mapped[int | None] = mapped_column(alchemy.ForeignKey("contexts.id"), nullable=True, index=True)
    started_at: Mapped[datetime] = mapped_column(alchemy.DateTime(timezone=True), index=True)
    ended_at: Mapped[datetime | None] = mapped_column(alchemy.DateTime(timezone=True), nullable=True)
    # 'active' while its session is still open (the segment may still change), 'closed' afterwards.
    status: Mapped[str] = mapped_column(default="active", server_default="active")
    title: Mapped[str | None] = mapped_column(nullable=True)
    # A representative resource reference used for display, e.g. "folder:core".
    anchor: Mapped[str | None] = mapped_column(nullable=True, index=True)
    active_seconds: Mapped[float] = mapped_column(default=0.0, server_default="0")
    # Unit-length float32 embedding centroid of the segment's items, and the model that produced it.
    centroid: Mapped[bytes | None] = mapped_column(alchemy.LargeBinary, nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(nullable=True)
    # 'rule' (shared anchor), 'similarity' (centroid), 'new' (opened its context), or 'user'.
    assignment_method: Mapped[str | None] = mapped_column(nullable=True)
    assignment_reason: Mapped[str | None] = mapped_column(nullable=True)
    assignment_scores: Mapped[list[Any]] = mapped_column(alchemy.JSON, default=list, server_default="[]")
    assigned_at: Mapped[datetime | None] = mapped_column(alchemy.DateTime(timezone=True), nullable=True)
    summary: Mapped[str | None] = mapped_column(nullable=True)
    decisions: Mapped[list[Any]] = mapped_column(alchemy.JSON, default=list)
    unfinished_work: Mapped[list[Any]] = mapped_column(alchemy.JSON, default=list)


class AssignmentFields:
    context_id: Mapped[int | None] = mapped_column(alchemy.ForeignKey("contexts.id"), nullable=True, index=True)
    segment_id: Mapped[int | None] = mapped_column(alchemy.ForeignKey("segments.id", ondelete="SET NULL"), nullable=True, index=True)
    assignment_status: Mapped[str] = mapped_column(default="pending", server_default="pending", index=True)
    assignment_reason: Mapped[str | None] = mapped_column(nullable=True)
    assignment_scores: Mapped[list[Any]] = mapped_column(alchemy.JSON, default=list)
    assignment_method: Mapped[str | None] = mapped_column(nullable=True)
    assigned_at: Mapped[datetime | None] = mapped_column(alchemy.DateTime(timezone=True), nullable=True)
    assignment_error: Mapped[str | None] = mapped_column(nullable=True)
    assignment_model: Mapped[str | None] = mapped_column(nullable=True)
    assignment_revision: Mapped[int] = mapped_column(default=0, server_default="0")


def assignment_constraints() -> tuple[Any, ...]:
    # A row may sit in a segment that has no context yet (an unassigned segment). When the segment's
    # context changes, the context pipeline updates the segment's rows in the same transaction.
    return (
        alchemy.CheckConstraint("assignment_status IN ('pending','processing','assigned','unassigned','error')"),
        alchemy.CheckConstraint("assignment_method IS NULL OR assignment_method IN ('classifier','rule','similarity','new','user')"),
        alchemy.CheckConstraint("assignment_status != 'assigned' OR context_id IS NOT NULL"),
        alchemy.CheckConstraint("assignment_status != 'unassigned' OR context_id IS NULL"),
        alchemy.CheckConstraint("assignment_revision >= 0"),
    )


class DesktopActivity(AssignmentFields, Base):
    __tablename__ = "desktop_activities"
    __table_args__ = (*assignment_constraints(), alchemy.CheckConstraint("ended_at IS NULL OR ended_at >= started_at"))

    id: Mapped[int] = mapped_column(primary_key=True)
    capture_id: Mapped[str] = mapped_column(unique=True, default=lambda: str(uuid4()))
    platform: Mapped[str] = mapped_column(default="unknown")
    application: Mapped[str | None] = mapped_column(nullable=True)
    window_title: Mapped[str | None] = mapped_column(nullable=True, index=True)
    file_id: Mapped[int | None] = mapped_column(alchemy.ForeignKey("files.id", ondelete="SET NULL"), nullable=True, index=True)
    type: Mapped[str]
    started_at: Mapped[datetime] = mapped_column(alchemy.DateTime(timezone=True), index=True)
    ended_at: Mapped[datetime | None] = mapped_column(alchemy.DateTime(timezone=True), nullable=True)
    data: Mapped[dict[str, Any]] = mapped_column(alchemy.JSON, default=dict)


class FileEvent(AssignmentFields, Base):
    __tablename__ = "file_events"
    __table_args__ = assignment_constraints()

    id: Mapped[int] = mapped_column(primary_key=True)
    capture_id: Mapped[str] = mapped_column(unique=True, default=lambda: str(uuid4()))
    file_id: Mapped[int | None] = mapped_column(alchemy.ForeignKey("files.id", ondelete="SET NULL"), nullable=True, index=True)
    type: Mapped[str]
    occurred_at: Mapped[datetime] = mapped_column(alchemy.DateTime(timezone=True), index=True)
    path: Mapped[str]
    old_path: Mapped[str | None] = mapped_column(nullable=True)
    data: Mapped[dict[str, Any]] = mapped_column(alchemy.JSON, default=dict)


class BrowserCaptureRecord(AssignmentFields, Base):
    __tablename__ = "browser_captures"
    __table_args__ = assignment_constraints()

    id: Mapped[str] = mapped_column(primary_key=True)
    resource_id: Mapped[int] = mapped_column(alchemy.ForeignKey("browser_resources.id"), index=True)
    occurred_at: Mapped[datetime] = mapped_column(alchemy.DateTime(timezone=True), index=True)
    received_at: Mapped[datetime] = mapped_column(default=utcnow)
    payload_hash: Mapped[str]
    data: Mapped[dict[str, Any]] = mapped_column(alchemy.JSON, default=dict)


class MediaSpanRecord(Base):
    __tablename__ = "media_spans"
    __table_args__ = (alchemy.CheckConstraint("ended_at >= started_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    segment_id: Mapped[int | None] = mapped_column(alchemy.ForeignKey("segments.id", ondelete="SET NULL"), nullable=True, index=True)
    platform: Mapped[str]
    application: Mapped[str]
    title: Mapped[str | None] = mapped_column(nullable=True)
    artist: Mapped[str | None] = mapped_column(nullable=True)
    started_at: Mapped[datetime] = mapped_column(alchemy.DateTime(timezone=True), index=True)
    ended_at: Mapped[datetime] = mapped_column(alchemy.DateTime(timezone=True))
    data: Mapped[dict[str, Any]] = mapped_column(alchemy.JSON, default=dict)


class Reminder(Base):
    __tablename__ = "reminders"
    __table_args__ = (
        alchemy.CheckConstraint("length(trim(title)) > 0 AND length(title) <= 200"),
        alchemy.CheckConstraint("length(note) <= 2000"),
        alchemy.CheckConstraint("repeat IN ('once','daily','weekly')"),
        alchemy.CheckConstraint("status IN ('active','done')"),
        alchemy.CheckConstraint("source_kind IN ('manual','email','email_sent','video','import','calendar','course')"),
        alchemy.CheckConstraint("source_quote IS NULL OR length(source_quote) <= 300"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(alchemy.String(200))
    note: Mapped[str] = mapped_column(alchemy.String(2000), default="", server_default="")
    due_at: Mapped[datetime | None] = mapped_column(alchemy.DateTime(timezone=True), nullable=True, index=True)
    all_day: Mapped[bool] = mapped_column(default=False, server_default="0")
    repeat: Mapped[str] = mapped_column(default="once", server_default="once")
    status: Mapped[str] = mapped_column(default="active", server_default="active", index=True)
    done_at: Mapped[datetime | None] = mapped_column(alchemy.DateTime(timezone=True), nullable=True)
    notified_at: Mapped[datetime | None] = mapped_column(alchemy.DateTime(timezone=True), nullable=True)
    source_kind: Mapped[str] = mapped_column(default="manual", server_default="manual")
    source_ref: Mapped[dict[str, Any] | None] = mapped_column(alchemy.JSON, nullable=True)
    source_quote: Mapped[str | None] = mapped_column(alchemy.String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(alchemy.DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(alchemy.DateTime(timezone=True), default=utcnow)


class ReminderSuggestion(Base):
    __tablename__ = "reminder_suggestions"
    __table_args__ = (
        alchemy.CheckConstraint("length(trim(title)) > 0 AND length(title) <= 200"),
        alchemy.CheckConstraint("length(note) <= 2000"),
        alchemy.CheckConstraint("repeat IN ('once','daily','weekly')"),
        alchemy.CheckConstraint("kind IN ('deadline','meeting','todo','commitment','watch_later','continue')"),
        alchemy.CheckConstraint("source_kind IN ('manual','email','email_sent','video','import','calendar','course')"),
        alchemy.CheckConstraint("source_quote IS NULL OR length(source_quote) <= 300"),
        alchemy.CheckConstraint("status IN ('pending','accepted','dismissed')"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(alchemy.String(200))
    note: Mapped[str] = mapped_column(alchemy.String(2000), default="", server_default="")
    due_at: Mapped[datetime | None] = mapped_column(alchemy.DateTime(timezone=True), nullable=True)
    all_day: Mapped[bool] = mapped_column(default=False, server_default="0")
    repeat: Mapped[str] = mapped_column(default="once", server_default="once")
    kind: Mapped[str] = mapped_column(alchemy.String(32))
    source_kind: Mapped[str] = mapped_column(alchemy.String(32))
    source_ref: Mapped[dict[str, Any] | None] = mapped_column(alchemy.JSON, nullable=True)
    source_quote: Mapped[str | None] = mapped_column(alchemy.String(300), nullable=True)
    status: Mapped[str] = mapped_column(default="pending", server_default="pending", index=True)
    decided_at: Mapped[datetime | None] = mapped_column(alchemy.DateTime(timezone=True), nullable=True)
    dedupe_key: Mapped[str] = mapped_column(alchemy.String, unique=True)
    reminder_id: Mapped[int | None] = mapped_column(
        alchemy.ForeignKey("reminders.id", ondelete="SET NULL"), nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(alchemy.DateTime(timezone=True), default=utcnow)


class Summary(Base):
    __tablename__ = "summaries"
    __table_args__ = (
        alchemy.UniqueConstraint("scope", "ref_id"),
        alchemy.CheckConstraint("scope IN ('segment','context')"),
        alchemy.CheckConstraint("length(trim(text)) > 0 AND length(text) <= 1200"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    scope: Mapped[str] = mapped_column(alchemy.String(16), index=True)
    ref_id: Mapped[int] = mapped_column(index=True)
    text: Mapped[str] = mapped_column(alchemy.String(1200))
    sources: Mapped[list[Any]] = mapped_column(alchemy.JSON, default=list, server_default="[]")
    input_hash: Mapped[str] = mapped_column(alchemy.String(64))
    model: Mapped[str] = mapped_column(alchemy.String(120), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(alchemy.DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(alchemy.DateTime(timezone=True), default=utcnow)


class Insight(Base):
    __tablename__ = "insights"
    __table_args__ = (
        alchemy.CheckConstraint("length(trim(signal)) > 0 AND length(signal) <= 32"),
        alchemy.CheckConstraint("length(trim(need)) > 0 AND length(need) <= 200"),
        alchemy.CheckConstraint("length(why) <= 300"),
        alchemy.CheckConstraint("length(trim(title)) > 0 AND length(title) <= 120"),
        alchemy.CheckConstraint("web_query IS NULL OR length(web_query) <= 300"),
        alchemy.CheckConstraint("status IN ('new','needs_approval','seen','saved','dismissed')"),
        alchemy.CheckConstraint("feedback IS NULL OR feedback IN ('useful','not_useful','not_now')"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    context_id: Mapped[int | None] = mapped_column(
        alchemy.ForeignKey("contexts.id", ondelete="SET NULL"), nullable=True, index=True,
    )
    signal: Mapped[str] = mapped_column(alchemy.String(32), index=True)
    need: Mapped[str] = mapped_column(alchemy.String(200))
    why: Mapped[str] = mapped_column(alchemy.String(300), default="", server_default="")
    title: Mapped[str] = mapped_column(alchemy.String(120))
    body: Mapped[list[Any]] = mapped_column(alchemy.JSON, default=list, server_default="[]")
    sources: Mapped[list[Any]] = mapped_column(alchemy.JSON, default=list, server_default="[]")
    web_query: Mapped[str | None] = mapped_column(alchemy.String(300), nullable=True)
    status: Mapped[str] = mapped_column(alchemy.String(20), default="new", server_default="new", index=True)
    feedback: Mapped[str | None] = mapped_column(alchemy.String(20), nullable=True)
    feedback_at: Mapped[datetime | None] = mapped_column(alchemy.DateTime(timezone=True), nullable=True)
    note_id: Mapped[str | None] = mapped_column(alchemy.String(260), nullable=True)
    dedupe_key: Mapped[str] = mapped_column(alchemy.String, unique=True)
    input_hash: Mapped[str] = mapped_column(alchemy.String(64))
    model: Mapped[str] = mapped_column(alchemy.String(120), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(alchemy.DateTime(timezone=True), default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(alchemy.DateTime(timezone=True), default=utcnow)


def initialize_database(database_engine: alchemy.Engine = engine) -> None:
    from .migrations import migrate
    migrate(database_engine)


if __name__ == "__main__":
    initialize_database()
