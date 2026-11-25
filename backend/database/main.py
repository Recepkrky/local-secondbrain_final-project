from pathlib import Path
from datetime import datetime, timezone
from typing import Any

import sqlalchemy as alchemy
from sqlalchemy.orm import Mapped, Session, sessionmaker, mapped_column, declarative_base

DATABASE_PATH: Path = Path(__file__).resolve().parents[2] / "my_database.db"
engine: alchemy.Engine = alchemy.create_engine(f"sqlite:///{DATABASE_PATH}")

session: sessionmaker[Session] = sessionmaker(bind=engine)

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


class BrowserReceipt(Base):
    __tablename__: str = "browser_receipts"

    # Retain delivery IDs even after an item receives a newer snapshot.
    event_id: Mapped[str] = mapped_column(primary_key=True)
    payload_hash: Mapped[str]
    resource_id: Mapped[int] = mapped_column(alchemy.ForeignKey("browser_resources.id"))
    received_at: Mapped[datetime] = mapped_column(default=utcnow)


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
    __tablename__: str = "segments"

    id: Mapped[int] = mapped_column(primary_key=True)
    context_id: Mapped[int] = mapped_column(alchemy.ForeignKey("contexts.id"), index=True)
    started_at: Mapped[datetime]
    ended_at: Mapped[datetime | None] = mapped_column(nullable=True)
    summary: Mapped[str | None] = mapped_column(nullable=True)
    decisions: Mapped[list[Any]] = mapped_column(alchemy.JSON, default=list)
    resources: Mapped[list[Any]] = mapped_column(alchemy.JSON, default=list)
    unfinished_work: Mapped[list[Any]] = mapped_column(alchemy.JSON, default=list)


class Activity(Base):
    __tablename__: str = "activities"

    id: Mapped[int] = mapped_column(primary_key=True)
    capture_id: Mapped[str | None] = mapped_column(unique=True, nullable=True)
    source: Mapped[str | None] = mapped_column(nullable=True)
    context_id: Mapped[int | None] = mapped_column(alchemy.ForeignKey("contexts.id"), nullable=True)
    classification_status: Mapped[str] = mapped_column(default="pending")
    classification_scores: Mapped[list[Any]] = mapped_column(alchemy.JSON, default=list)
    classification_error: Mapped[str | None] = mapped_column(nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(alchemy.DateTime(timezone=True), index=True)
    type: Mapped[str]
    application: Mapped[str | None] = mapped_column(nullable=True)
    role: Mapped[str | None] = mapped_column(nullable=True)
    name: Mapped[str | None] = mapped_column(nullable=True)
    data: Mapped[dict[str, Any]] = mapped_column(alchemy.JSON, default=dict)
    segment_id: Mapped[int | None] = mapped_column(alchemy.ForeignKey("segments.id"), nullable=True)
    file_id: Mapped[int | None] = mapped_column(alchemy.ForeignKey("files.id"), nullable=True)
    browser_resource_id: Mapped[int | None] = mapped_column(
        alchemy.ForeignKey("browser_resources.id"), nullable=True
    )


def initialize_database(database_engine: alchemy.Engine = engine) -> None:
    with database_engine.begin() as connection:
        # The HTTP receiver and watcher may start together.
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        tables = set(alchemy.inspect(connection).get_table_names())
        renames = (("folders", "virtualfolders"), ("folder_files", "virtualfolderfiles"))
        for old, new in renames:
            if old in tables and new in tables:
                raise RuntimeError(f"Both {old} and {new} exist; refusing an ambiguous migration")
        for old, new in renames:
            if old in tables:
                connection.exec_driver_sql(f'ALTER TABLE "{old}" RENAME TO "{new}"')

        Base.metadata.create_all(connection)
        columns = {column["name"] for column in alchemy.inspect(connection).get_columns("files")}
        for name, definition in {
            "index_status": "VARCHAR NOT NULL DEFAULT 'pending'", "last_error": "VARCHAR",
            "project_id": "INTEGER REFERENCES projects(id)",
        }.items():
            if name not in columns:
                connection.exec_driver_sql(f"ALTER TABLE files ADD COLUMN {name} {definition}")

        chunk_columns = {column["name"] for column in alchemy.inspect(connection).get_columns("chunks")}
        for name, definition in {
            "page": "INTEGER", "heading": "VARCHAR", "section_index": "INTEGER",
            "start_char": "INTEGER", "end_char": "INTEGER",
        }.items():
            if name not in chunk_columns:
                connection.exec_driver_sql(f"ALTER TABLE chunks ADD COLUMN {name} {definition}")

        activity_columns = {c["name"] for c in alchemy.inspect(connection).get_columns("activities")}
        for name, definition in {
            "capture_id": "VARCHAR", "source": "VARCHAR", "context_id": "INTEGER REFERENCES contexts(id)",
            "classification_status": "VARCHAR NOT NULL DEFAULT 'pending'",
            "classification_scores": "JSON NOT NULL DEFAULT '[]'", "classification_error": "VARCHAR",
        }.items():
            if name not in activity_columns:
                connection.exec_driver_sql(f"ALTER TABLE activities ADD COLUMN {name} {definition}")
        connection.exec_driver_sql("CREATE UNIQUE INDEX IF NOT EXISTS ix_activity_capture_id ON activities(capture_id)")

        # Old chunks need source offsets before retrieval can safely show text.
        connection.exec_driver_sql(
            "UPDATE files SET index_status = 'pending' WHERE index_status = 'indexed' "
            "AND id IN (SELECT file_id FROM chunks WHERE section_index IS NULL "
            "OR start_char IS NULL OR end_char IS NULL)"
        )


if __name__ == "__main__":
    initialize_database()
