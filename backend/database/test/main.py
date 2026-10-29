from pathlib import Path

import sqlalchemy as alchemy
from sqlalchemy.orm import Mapped, mapped_column, declarative_base
from eralchemy import render_er

Base = declarative_base()


class File(Base):
    __tablename__: str = "files"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    path: Mapped[str] = mapped_column(alchemy.String, unique=True)
    hash: Mapped[str] = mapped_column(alchemy.String)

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


class Folder(Base):
    __tablename__: str = "folders"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(alchemy.String)


class FolderFile(Base):
    __tablename__: str = "folder_files"

    folder_id: Mapped[int] = mapped_column(
        alchemy.ForeignKey("folders.id"), primary_key=True
    )
    file_id: Mapped[int] = mapped_column(
        alchemy.ForeignKey("files.id"), primary_key=True
    )

# The schema may need to change. We need to get context of the projects but tables are only creted to record the virtual directories not the real directories.
        


class Link(Base):
    __tablename__: str = "links"

    source_id: Mapped[int] = mapped_column(
        alchemy.ForeignKey("files.id"), primary_key=True
    )
    target_id: Mapped[int] = mapped_column(
        alchemy.ForeignKey("files.id"), primary_key=True
    )


class FileEvent(Base):
    __tablename__: str = "file_events"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    occurred_at: Mapped[str] = mapped_column(alchemy.String, index=True)
    status: Mapped[str] = mapped_column(alchemy.String)
    path: Mapped[str] = mapped_column(alchemy.String)
    old_path: Mapped[str | None] = mapped_column(alchemy.String, nullable=True)
    file_id: Mapped[int | None] = mapped_column(alchemy.Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(alchemy.String, nullable=True)


class FocusSpanRecord(Base):
    __tablename__: str = "focus_spans"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    platform: Mapped[str] = mapped_column(alchemy.String)
    app_name: Mapped[str] = mapped_column(alchemy.String)
    app_id: Mapped[str | None] = mapped_column(alchemy.String, nullable=True)
    window_title: Mapped[str | None] = mapped_column(alchemy.String, nullable=True)
    document_path: Mapped[str | None] = mapped_column(alchemy.String, nullable=True)
    started_at: Mapped[str] = mapped_column(alchemy.String, index=True)
    ended_at: Mapped[str] = mapped_column(alchemy.String)
    duration_seconds: Mapped[int] = mapped_column(alchemy.Integer)
    end_reason: Mapped[str] = mapped_column(alchemy.String)
    kind: Mapped[str] = mapped_column(alchemy.String, default="active", server_default="active")


class MediaSpanRecord(Base):
    __tablename__: str = "media_spans"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    platform: Mapped[str] = mapped_column(alchemy.String)
    app_name: Mapped[str] = mapped_column(alchemy.String)
    app_id: Mapped[str] = mapped_column(alchemy.String)
    title: Mapped[str | None] = mapped_column(alchemy.String, nullable=True)
    artist: Mapped[str | None] = mapped_column(alchemy.String, nullable=True)
    album: Mapped[str | None] = mapped_column(alchemy.String, nullable=True)
    track_id: Mapped[str | None] = mapped_column(alchemy.String, nullable=True)
    started_at: Mapped[str] = mapped_column(alchemy.String, index=True)
    ended_at: Mapped[str] = mapped_column(alchemy.String)
    duration_seconds: Mapped[int] = mapped_column(alchemy.Integer)
    end_reason: Mapped[str] = mapped_column(alchemy.String)


def visualize_database() -> None:
    output_path: Path = Path(__file__).resolve().with_name("visualized.png")
    render_er(Base, str(output_path))


if __name__ == "__main__":
    visualize_database()


