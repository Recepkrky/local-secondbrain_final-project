
import fcntl
import os
from _thread import LockType
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import monotonic, sleep, time
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from backend.database.main import Chunk, File, LinkRequest, Link, initialize_database, session
from backend.activity.intake import link_document
from backend.database.projects import find_project_id
from backend.embedding.main import EmbeddingStore, LocatedChunk, chunk_document
from backend.fileTrack.ignore import IGNORE_FILES, IgnoreMatcher
from backend.parser import Document, SUPPORTED_SUFFIXES, parse_document
from backend.parser.text import parse_markdown, parse_text

EXCLUDED_NAMES: frozenset[str] = frozenset({".git", ".venv", "__pycache__", "node_modules"})


class FileChanged(Exception):
    pass


def is_ignore_file(path: Path, watch_root: Path | None) -> bool:
    if watch_root is None or path.name not in IGNORE_FILES:
        return False
    resolved: Path = path.resolve()
    if not resolved.is_relative_to(watch_root):
        return False
    parent_parts: tuple[str, ...] = resolved.parent.relative_to(watch_root).parts
    return not any(part in EXCLUDED_NAMES or part.startswith(".") for part in parent_parts)


def is_excluded_directory(
    directory: Path, excluded_folders: tuple[Path, ...] = (), ignore: IgnoreMatcher | None = None,
) -> bool:
    name: str = directory.name
    if name in EXCLUDED_NAMES or name.startswith("."):
        return True
    resolved: Path = directory.resolve()
    if any(resolved == folder.resolve() or folder.resolve() in resolved.parents
           for folder in excluded_folders):
        return True
    return ignore is not None and ignore.is_ignored(resolved, is_dir=True)


def is_supported_file(
    path: Path, excluded_folders: tuple[Path, ...] = (), ignore: IgnoreMatcher | None = None,
) -> bool:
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
    if any(resolved == folder.resolve() or folder.resolve() in resolved.parents
           for folder in excluded_folders):
        return False
    return ignore is None or (resolved.is_relative_to(ignore.root) and not ignore.is_ignored(resolved))


def disk_path(path: Path) -> Path:
    # macOS disks ignore case: "notes.md" still opens "Notes.md". F_GETPATH gives the
    # stored spelling, so each file keeps one database path. Linux has no F_GETPATH.
    path = path.resolve()
    if not hasattr(fcntl, "F_GETPATH"):
        return path
    try:
        descriptor: int = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return path
    try:
        stored: bytes = fcntl.fcntl(descriptor, fcntl.F_GETPATH, bytes(1024))
    except OSError:
        return path
    finally:
        os.close(descriptor)
    return Path(os.fsdecode(stored.split(b"\0", 1)[0]))


def exists_as_spelled(path: Path) -> bool:
    # After a rename that only changes case, the old spelling still exists() on macOS.
    return path.exists() and disk_path(path) == path.resolve()


def file_signature(path: Path) -> tuple[int, int, int, int]:
    stat = path.stat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def wait_for_stable_file(path: Path, quiet_seconds: float = 2, timeout: float = 30) -> None:
    deadline: float = monotonic() + timeout
    previous: tuple[int, int, int, int] = file_signature(path)
    # Count the quiet time since the last change, so files untouched for a while (e.g. at
    # startup) are not waited for. ctime, not mtime: Finder copies keep the old mtime.
    stable_since: float = monotonic() - max(0.0, time() - previous[3] / 1e9)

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


def read_document(path: Path) -> Document:
    if path.suffix.lower() == ".txt":
        return parse_text(path)
    if path.suffix.lower() == ".md":
        return parse_markdown(path)
    return parse_document(path)


def extract_text(path: Path) -> str:
    return "\n".join(section.text for section in read_document(path).sections)


class FilePipeline:

    def __init__(
        self, embeddings: EmbeddingStore | None = None,
        sessions: sessionmaker[Session] = session,
        excluded_folders: tuple[Path, ...] = (), stable_seconds: float = 2,
        watch_root: Path | None = None,
    ) -> None:
        self.embeddings: EmbeddingStore = embeddings or EmbeddingStore()
        self.sessions: sessionmaker[Session] = sessions
        self.excluded_folders: tuple[Path, ...] = excluded_folders
        self.stable_seconds: float = stable_seconds
        self.watch_root: Path | None = watch_root.resolve() if watch_root is not None else None
        self.ignore: IgnoreMatcher | None = IgnoreMatcher(self.watch_root) if self.watch_root is not None else None

        self._lock: LockType = Lock()

        with sessions() as database:
            initialize_database(database.get_bind())


    def set_watch_root(self, watch_root: Path) -> None:
        resolved: Path = watch_root.resolve()
        if self.watch_root == resolved and self.ignore is not None:
            return
        self.watch_root = resolved
        self.ignore = IgnoreMatcher(resolved)


    def is_supported(self, path: Path) -> bool:
        return is_supported_file(path, self.excluded_folders, self.ignore)


    def tracked_paths(self) -> set[str]:
        with self.sessions() as database:
            return set(database.scalars(select(File.path)))


    def iter_watch_files(self, directory: Path) -> list[Path]:
        root: Path = directory.resolve()
        found: list[Path] = []
        for current, dirnames, filenames in os.walk(root):
            current_path: Path = Path(current)
            dirnames[:] = sorted(
                name for name in dirnames
                if not is_excluded_directory(current_path / name, self.excluded_folders, self.ignore)
            )
            for filename in sorted(filenames):
                candidate: Path = current_path / filename
                if self.is_supported(candidate):
                    found.append(candidate)
        return found


    def process(self, path: Path) -> dict[str, Any]:
        with self._lock:
            return self._process(disk_path(path))


    def _process(self, path: Path) -> dict[str, Any]:
        info: dict[str, Any] = {"name": path.name, "path": str(path)}
        if not self.is_supported(path):
            return {**info, "status": "ignored"}

        file_id: int | None = None

        try:
            wait_for_stable_file(path, self.stable_seconds)
            digest: str = hash_file(path)

            moved: dict[str, Any] | None = self._adopt_missing(path, digest)
            if moved is not None:
                return moved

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
                is_new: bool = file is None
                if file is None:
                    file = File(path=str(path), hash=digest)
                    database.add(file)
                file.project_id = find_project_id(database, path)
                file.hash = digest
                file.index_status = "processing"
                file.last_error = None
                database.flush()
                file_id = file.id
                if is_new:
                    # Windows that showed this document before it was indexed.
                    link_document(database, file_id, str(path))


            document: Document = read_document(path)
            chunks: list[LocatedChunk] = chunk_document(document, self.embeddings.model)
            vectors, file_vector = self.embeddings.embed([chunk.text for chunk in chunks])

            if hash_file(path) != digest:
                raise FileChanged("File changed during embedding")


            # Persist chunk metadata only.
            with self.sessions.begin() as database:
                database.execute(delete(Chunk).where(Chunk.file_id == file_id))
                rows: list[Chunk] = [Chunk(
                    file_id=file_id, chunk_index=i, page=chunk.page, heading=chunk.heading,
                    section_index=chunk.section_index, start_char=chunk.start_char, end_char=chunk.end_char,
                ) for i, chunk in enumerate(chunks)]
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
                database.merge(LinkRequest(file_id=file_id, digest=digest))
            return {**info, "file_id": file_id, "chunks": len(chunks), "status": "indexed",
                    "warnings": document.warnings}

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


    def _adopt_missing(self, path: Path, digest: str) -> dict[str, Any] | None:
        with self.sessions() as database:
            if database.scalar(select(File.id).where(File.path == str(path))) is not None:
                return None
            candidates: list[File] = [file for file in database.scalars(select(File).where(
                File.hash == digest, File.index_status == "indexed"
            )) if not exists_as_spelled(Path(file.path)) and Path(file.path).suffix.lower() == path.suffix.lower()]
        if len(candidates) != 1:
            return None
        file: File = candidates[0]
        if not self.embeddings.contains(file.id, digest):
            return None
        return self._relocate(file.id, Path(file.path), path, digest)


    def _relocate(self, file_id: int, source: Path, destination: Path, digest: str) -> dict[str, Any]:
        if exists_as_spelled(source) or hash_file(destination) != digest:
            raise FileChanged("File changed while moving")
        with self.sessions.begin() as database:
            file: File = database.get(File, file_id)
            file.path = str(destination)
            file.project_id = find_project_id(database, destination)
        try:
            if hash_file(destination) != digest:
                raise FileChanged("File changed after moving")
        except (OSError, FileChanged) as error:
            self._invalidate(file_id, "pending", str(error))
            raise
        return {"name": destination.name, "path": str(destination), "old_path": str(source),
                "file_id": file_id, "status": "moved"}


    def move(self, source: Path, destination: Path) -> dict[str, Any]:
        with self._lock:
            source, destination = source.resolve(), disk_path(destination)
            if not self.is_supported(destination):
                return self._delete(source)
            if exists_as_spelled(source) or not destination.exists():
                return self._process(destination)
            try:
                wait_for_stable_file(destination, self.stable_seconds)
                digest: str = hash_file(destination)
                with self.sessions() as database:
                    file: File | None = database.scalar(select(File).where(File.path == str(source)))
                    target: File | None = database.scalar(select(File).where(File.path == str(destination)))
                if file is None:
                    return self._process(destination)
                if target is not None and target.id != file.id:
                    removed: dict[str, Any] = self._delete(destination)
                    if removed["status"] == "retry":
                        return {**removed, "status": "retry"}
                if (file.hash == digest and file.index_status == "indexed"
                        and source.suffix.lower() == destination.suffix.lower()
                        and self.embeddings.contains(file.id, digest)):
                    return self._relocate(file.id, source, destination, digest)
                with self.sessions.begin() as database:
                    saved: File = database.get(File, file.id)
                    saved.path = str(destination)
                    saved.index_status = "pending"
                return self._process(destination)
            except Exception as error:
                return {"name": destination.name, "path": str(destination), "status": "retry", "error": str(error)}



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


    def paths_under(self, directory: Path) -> list[Path]:
        # Exact prefix: LIKE ignores case in SQLite and treats "_" as a wildcard.
        prefix: str = str(directory.resolve()) + os.sep
        with self.sessions() as database:
            return [Path(path) for path in database.scalars(
                select(File.path).where(func.substr(File.path, 1, len(prefix)) == prefix)
            )]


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
                if not Path(file.path).exists():
                    paths.append(Path(file.path))
                    continue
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
