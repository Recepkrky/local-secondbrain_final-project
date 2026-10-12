
from _thread import LockType
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import monotonic, sleep
from typing import Any

from pypdf import PdfReader
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session, sessionmaker

from backend.database.main import Chunk, File, FolderFile, Link, initialize_database, session
from backend.embedding.main import EmbeddingStore, chunk_text

SUPPORTED_SUFFIXES: frozenset[str] = frozenset({".txt", ".pdf"})
EXCLUDED_NAMES: frozenset[str] = frozenset({".git", ".venv", "__pycache__", "node_modules"})


class FileChanged(Exception):
    pass


def is_supported_file(path: Path, excluded_folders: tuple[Path, ...] = ()) -> bool:
    path = path.absolute()

    if path.suffix.lower() not in SUPPORTED_SUFFIXES:
        return False
    if any(part in EXCLUDED_NAMES or part.startswith(".") for part in path.parts):
        return False

    name: str = path.name.lower()
    if name.startswith(("~", "#")) or name.endswith(("~", "#")):
        return False
    if any(marker in name for marker in (
        ".tmp.", ".temp.", ".part.", ".partial.", ".crdownload.", ".swp.", ".bak.", ".lock."
    )):
        return False

    resolved: Path = path.resolve()
    return not any(resolved == folder.resolve() or folder.resolve() in resolved.parents
                   for folder in excluded_folders)


def file_signature(path: Path) -> tuple[int, int, int, int]:
    stat = path.stat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def wait_for_stable_file(path: Path, quiet_seconds: float = 2, timeout: float = 30) -> None:
    deadline: float = monotonic() + timeout
    previous: tuple[int, int, int, int] = file_signature(path)
    stable_since: float = monotonic()

    while monotonic() < deadline:
        if monotonic() - stable_since >= quiet_seconds:
            return
        sleep(min(0.2, quiet_seconds))
        current: tuple[int, int, int, int] = file_signature(path)
        if current != previous:
            previous = current
            stable_since = monotonic()

    raise FileChanged("File is still being written")


def hash_file(path: Path) -> str:
    before: tuple[int, int, int, int] = file_signature(path)
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)

    if file_signature(path) != before:
        raise FileChanged("File changed while hashing")
    return digest.hexdigest()


def extract_text(path: Path) -> str:
    if path.suffix.lower() == ".txt":
        return path.read_text(encoding="utf-8", errors="replace")

    if path.suffix.lower() == ".pdf":
        with path.open("rb") as stream:
            reader: PdfReader = PdfReader(stream)
            return "\n".join(page.extract_text() or "" for page in reader.pages)
    raise ValueError("Unsupported file format")


class FilePipeline:

    def __init__(
        self, embeddings: EmbeddingStore | None = None,
        sessions: sessionmaker[Session] = session,
        excluded_folders: tuple[Path, ...] = (), stable_seconds: float = 2,
    ) -> None:
        self.embeddings: EmbeddingStore = embeddings or EmbeddingStore()
        self.sessions: sessionmaker[Session] = sessions
        self.excluded_folders: tuple[Path, ...] = excluded_folders
        self.stable_seconds: float = stable_seconds

        self._lock: LockType = Lock()

        with sessions() as database:
            initialize_database(database.get_bind())


    def process(self, path: Path) -> dict[str, Any]:
        with self._lock:
            return self._process(path.resolve())


    def _process(self, path: Path) -> dict[str, Any]:
        info: dict[str, Any] = {"name": path.name, "path": str(path)}
        if not is_supported_file(path, self.excluded_folders):
            return {**info, "status": "ignored"}

        file_id: int | None = None

        try:
            wait_for_stable_file(path, self.stable_seconds)
            digest: str = hash_file(path)

            with self.sessions() as database:
                existing: File | None = database.scalar(select(File).where(File.path == str(path)))
                indexed_id: int | None = (
                    existing.id if existing is not None and existing.hash == digest
                    and existing.index_status == "indexed" else None
                )
            if indexed_id is not None and self.embeddings.contains(indexed_id, digest):
                return {**info, "file_id": indexed_id, "status": "unchanged"}


            # Commit the file ID before model work.
            with self.sessions.begin() as database:
                file: File | None = database.scalar(select(File).where(File.path == str(path)))
                if file is None:
                    file = File(path=str(path), hash=digest)
                    database.add(file)
                file.hash = digest
                file.index_status = "processing"
                file.last_error = None
                database.flush()
                file_id = file.id


            text: str = extract_text(path)
            chunks: list[str] = chunk_text(text, self.embeddings.model)
            vectors, file_vector = self.embeddings.embed(chunks)

            if hash_file(path) != digest:
                raise FileChanged("File changed during embedding")


            # Persist chunk metadata only.
            with self.sessions.begin() as database:
                database.execute(delete(Chunk).where(Chunk.file_id == file_id))
                rows: list[Chunk] = [Chunk(file_id=file_id, chunk_index=i) for i in range(len(chunks))]
                database.add_all(rows)
                database.flush()
                chunk_ids: list[int] = [row.id for row in rows]


            self.embeddings.replace(file_id, digest, chunk_ids, vectors, file_vector)
            self.embeddings.persist()
            if hash_file(path) != digest:
                raise FileChanged("File changed while saving indexes")

            # Mark indexed after both indexes are saved.
            with self.sessions.begin() as database:
                database.get(File, file_id).index_status = "indexed"
            return {**info, "file_id": file_id, "chunks": len(chunks), "status": "indexed"}

        except FileNotFoundError:
            if path.exists():
                self._invalidate(file_id, "pending", "File was replaced during processing")
                return {**info, "status": "retry"}
            return self._delete(path)

        except FileChanged as error:
            self._invalidate(file_id, "pending", str(error))
            return {**info, "status": "retry", "error": str(error)}

        except Exception as error:
            try:
                if file_id is not None and hash_file(path) != digest:
                    self._invalidate(file_id, "pending", "File changed during processing")
                    return {**info, "status": "retry"}
            except (OSError, FileChanged):
                self._invalidate(file_id, "pending", "File changed during processing")
                return {**info, "status": "retry"}
            self._invalidate(file_id, "failed", str(error))
            return {**info, "status": "failed", "error": str(error)}



    def _invalidate(self, file_id: int | None, status: str, error: str) -> None:
        if file_id is None:
            return

        with self.sessions.begin() as database:
            file: File | None = database.get(File, file_id)
            if file is not None:
                file.index_status = status
                file.last_error = error
                database.execute(delete(Chunk).where(Chunk.file_id == file_id))

        try:
            self.embeddings.remove(file_id)
            self.embeddings.persist()
        except Exception:
            pass


    def remove(self, path: Path) -> dict[str, Any]:
        with self._lock:
            return self._delete(path.resolve())


    def _delete(self, path: Path) -> dict[str, Any]:
        info: dict[str, Any] = {"name": path.name, "path": str(path)}
        try:
            with self.sessions.begin() as database:
                file: File | None = database.scalar(select(File).where(File.path == str(path)))
                if file is None:
                    return {**info, "status": "deleted"}
                file_id: int = file.id
                file.index_status = "pending"

            self.embeddings.remove(file_id)
            self.embeddings.persist()

            with self.sessions.begin() as database:
                database.execute(delete(Chunk).where(Chunk.file_id == file_id))
                database.execute(delete(FolderFile).where(FolderFile.file_id == file_id))
                database.execute(delete(Link).where(or_(Link.source_id == file_id, Link.target_id == file_id)))
                database.execute(delete(File).where(File.id == file_id))
            return {**info, "status": "deleted"}
        except Exception as error:
            return {**info, "status": "retry", "error": str(error)}


    def recover(self) -> list[Path]:
        # Requeue incomplete or mismatched records.
        paths: list[Path] = []
        with self._lock:
            with self.sessions() as database:
                files: list[File] = list(database.scalars(select(File)))
                chunk_ids: dict[int, list[int]] = {
                    file.id: list(database.scalars(select(Chunk.id).where(Chunk.file_id == file.id)
                                                   .order_by(Chunk.chunk_index))) for file in files
                }

            self.embeddings.load_indexes()
            valid_ids: set[int] = {file.id for file in files}
            removed: bool = False

            for saved_id in list(self.embeddings.records):
                if int(saved_id) not in valid_ids:
                    self.embeddings.remove(int(saved_id))
                    removed = True

            for file in files:
                record: dict[str, Any] = self.embeddings.records.get(str(file.id), {})
                if (file.index_status != "indexed" or record.get("hash") != file.hash
                        or record.get("chunk_ids") != chunk_ids[file.id]):
                    with self.sessions.begin() as database:
                        database.get(File, file.id).index_status = "pending"
                    self.embeddings.remove(file.id)
                    removed = True
                    paths.append(Path(file.path))

            if removed:
                self.embeddings.persist()

        return paths
