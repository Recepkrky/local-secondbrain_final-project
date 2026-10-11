import sqlalchemy as alchemy
from sqlalchemy.orm import Mapped, Session, sessionmaker, mapped_column, declarative_base

engine: alchemy.Engine = alchemy.create_engine("sqlite:///my_database.db", echo=True)
session: sessionmaker[Session] = sessionmaker(bind=engine)

Base = declarative_base()


class File(Base):
    __tablename__: str = "files"

    id: Mapped[int] = mapped_column(primary_key=True)
    path: Mapped[str] = mapped_column(alchemy.String, unique=True)
    hash: Mapped[str] = mapped_column(alchemy.String)


class Chunk(Base):
    __tablename__: str = "chunks"

    id: Mapped[int] = mapped_column(primary_key=True)
    file_id: Mapped[int] = mapped_column(alchemy.ForeignKey("files.id"))
    chunk_index: Mapped[int] = mapped_column(alchemy.Integer)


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


if __name__ == "__main__":
    Base.metadata.create_all(engine)
