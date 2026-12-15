"""Independent copy of the source-history schema; never opens the application DB."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4
import sqlalchemy as alchemy
from sqlalchemy.orm import Mapped, mapped_column, declarative_base
from eralchemy import render_er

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


class VirtualFolder(Base):
    __tablename__: str = "virtualfolders"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(alchemy.String)


class VirtualFolderFile(Base):
    __tablename__: str = "virtualfolderfiles"

    folder_id: Mapped[int] = mapped_column(
        alchemy.ForeignKey("virtualfolders.id"), primary_key=True
    )
    file_id: Mapped[int] = mapped_column(
        alchemy.ForeignKey("files.id"), primary_key=True
    )
        


class Link(Base):
    __tablename__: str = "links"

    source_id: Mapped[int] = mapped_column(
        alchemy.ForeignKey("files.id"), primary_key=True
    )
    target_id: Mapped[int] = mapped_column(
        alchemy.ForeignKey("files.id"), primary_key=True
    )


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
    __tablename__: str = "contexts"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    description: Mapped[str] = mapped_column(default="")
    working_summary: Mapped[str | None] = mapped_column(nullable=True)
    status: Mapped[str] = mapped_column(default="active")
    project_id: Mapped[int | None] = mapped_column(alchemy.ForeignKey("projects.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)


class Segment(Base):
    __tablename__ = "segments"
    __table_args__ = (
        alchemy.UniqueConstraint("id", "context_id"),
        alchemy.CheckConstraint("status IN ('active','suspended','closed')"),
        alchemy.CheckConstraint("ended_at IS NULL OR ended_at >= started_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    context_id: Mapped[int] = mapped_column(alchemy.ForeignKey("contexts.id"), index=True)
    started_at: Mapped[datetime] = mapped_column(alchemy.DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(alchemy.DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(default="active", server_default="active")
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
    return (
        alchemy.CheckConstraint("assignment_status IN ('pending','processing','assigned','unassigned','error')"),
        alchemy.CheckConstraint("assignment_method IS NULL OR assignment_method IN ('classifier','rule','user')"),
        alchemy.CheckConstraint("segment_id IS NULL OR context_id IS NOT NULL"),
        alchemy.CheckConstraint("assignment_status != 'assigned' OR context_id IS NOT NULL"),
        alchemy.CheckConstraint("assignment_status != 'unassigned' OR context_id IS NULL"),
        alchemy.CheckConstraint("assignment_revision >= 0"),
        alchemy.ForeignKeyConstraint(["segment_id", "context_id"], ["segments.id", "segments.context_id"]),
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


def visualize_database(output_path: Path = Path("/tmp/core-database-schema.svg")) -> None:
    from graphviz import Source
    dot = render_er(Base, None, mode="dot", sort_mode="original").decode()
    dot = dot.replace('graph [rankdir=LR];', 'graph [rankdir=LR, bgcolor="white", pad="0.4", fontname="Helvetica", fontsize=19, labelloc=t, label="CORE — IMPLEMENTED SOURCE-SPECIFIC SCHEMA\\nContext/segment agreement is also enforced by composite foreign keys"];')
    dot = dot.replace('CELLBORDER="1" CELLPADDING="4"', 'CELLBORDER="1" COLOR="#c2cddd" CELLPADDING="5"')
    dot = dot.replace('<TR><TD><B><FONT POINT-SIZE="16">', '<TR><TD BGCOLOR="#163b70"><B><FONT COLOR="white" POINT-SIZE="16">')
    seen: set[str] = set()
    lines: list[str] = []
    for line in dot.splitlines():
        if line.startswith('"segments":"context_id" -- '):
            continue
        if ' -- ' in line:
            key = line.split(' [', 1)[0]
            if key in seen:
                continue
            seen.add(key)
            if line.startswith('"files":"id" -- "links":'):
                line = line.replace('headlabel=<<FONT>1</FONT>>', 'headlabel=<<FONT>0..N</FONT>>')
        lines.append(line)
    source = "\n".join(lines)
    output_path.write_bytes(source.encode() if output_path.suffix == ".dot" else Source(source).pipe(format=output_path.suffix.lstrip(".")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Render the schema without touching the application database")
    parser.add_argument("--output", type=Path, default=Path("/tmp/core-database-schema.svg"))
    visualize_database(parser.parse_args().output)
