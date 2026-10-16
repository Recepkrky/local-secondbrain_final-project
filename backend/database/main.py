from pathlib import Path

import sqlalchemy as alchemy
from sqlalchemy.orm import Mapped, Session, sessionmaker, mapped_column, declarative_base

DATABASE_PATH: Path = Path(__file__).resolve().parents[2] / "my_database.db"
engine: alchemy.Engine = alchemy.create_engine(f"sqlite:///{DATABASE_PATH}")

session: sessionmaker[Session] = sessionmaker(bind=engine)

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
        


class Link(Base):
    __tablename__: str = "links"

    source_id: Mapped[int] = mapped_column(
        alchemy.ForeignKey("files.id"), primary_key=True
    )
    target_id: Mapped[int] = mapped_column(
        alchemy.ForeignKey("files.id"), primary_key=True
    )


def initialize_database(database_engine: alchemy.Engine = engine) -> None:
    Base.metadata.create_all(database_engine)
    columns: set[str] = {
        column["name"] for column in alchemy.inspect(database_engine).get_columns("files")
    }

    additions: dict[str, str] = {
        "index_status": "VARCHAR NOT NULL DEFAULT 'pending'", "last_error": "VARCHAR",
    }

    with database_engine.begin() as connection:
        for name, definition in additions.items():
            if name not in columns:
                connection.exec_driver_sql(f"ALTER TABLE files ADD COLUMN {name} {definition}")

        chunk_columns: set[str] = {
            column["name"] for column in alchemy.inspect(connection).get_columns("chunks")
        }
        for name, definition in {
            "page": "INTEGER", "heading": "VARCHAR", "section_index": "INTEGER",
            "start_char": "INTEGER", "end_char": "INTEGER",
        }.items():
            if name not in chunk_columns:
                connection.exec_driver_sql(f"ALTER TABLE chunks ADD COLUMN {name} {definition}")

        # Old chunks need source offsets before retrieval can safely show text.
        connection.exec_driver_sql(
            "UPDATE files SET index_status = 'pending' WHERE index_status = 'indexed' "
            "AND id IN (SELECT file_id FROM chunks WHERE section_index IS NULL "
            "OR start_char IS NULL OR end_char IS NULL)"
        )


if __name__ == "__main__":
    initialize_database()
