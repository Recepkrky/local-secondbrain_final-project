
import fcntl
import os
import sys
from _thread import LockType
from collections.abc import Iterable
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import monotonic, sleep, time
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from backend.database.main import Chunk, File, LinkRequest, Link, initialize_database, session
from backend.activity.intake import link_document
from backend.embedding import fulltext
from backend.embedding.main import EmbeddingStore, LocatedChunk, chunk_document
from backend.fileTrack.ignore import COREIGNORE_NAME, GITIGNORE_NAME, IGNORE_FILES, IgnoreMatcher
from backend.parser import Document, SUPPORTED_SUFFIXES, parse_document
from backend.parser.text import parse_markdown, parse_text

EXCLUDED_NAMES: frozenset[str] = frozenset({".git", ".venv", "__pycache__", "node_modules"})


class FileChanged(Exception):
    pass


def is_ignore_file(path: Path, watch_roots: Path | Iterable[Path] | None) -> bool:
    if watch_roots is None or path.name not in IGNORE_FILES:
        return False
    roots: tuple[Path, ...] = (
        (watch_roots,) if isinstance(watch_roots, Path) else tuple(watch_roots)
    )
    if not roots:
        return False
    resolved: Path = path.resolve()
    for root in roots:
        resolved_root = root.resolve()
        if not resolved.is_relative_to(resolved_root):
            continue
        parent_parts: tuple[str, ...] = resolved.parent.relative_to(resolved_root).parts
        if not any(part in EXCLUDED_NAMES or part.startswith(".") for part in parent_parts):
            return True
    return False


def is_valid_document_name(path: Path) -> bool:
    if path.suffix.lower() not in SUPPORTED_SUFFIXES:
        return False
    name: str = path.name.lower()
    if name.startswith(("~", "#")) or name.endswith(("~", "#")):
        return False
    if any(marker in name for marker in (
        ".tmp.", ".temp.", ".part.", ".partial.", ".crdownload.", ".swp.", ".bak.", ".lock."
    )):
        return False
    return True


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

    if not is_valid_document_name(path):
        return False

    resolved: Path = path.resolve()
    if ignore is not None:
        if resolved == ignore.root or not resolved.is_relative_to(ignore.root):
            return False
        rel_parts: tuple[str, ...] = resolved.relative_to(ignore.root).parts
        if any(part in EXCLUDED_NAMES or part.startswith(".") for part in rel_parts):
            return False
    else:
        if any(part in EXCLUDED_NAMES or part.startswith(".") for part in path.parts):
            return False

    if any(resolved == folder.resolve() or folder.resolve() in resolved.parents
           for folder in excluded_folders):
        return False
    return ignore is None or not ignore.is_ignored(resolved)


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



def _drop_chunks(database: Session, file_id: int) -> None:
    """Delete a file's chunks and their keyword index rows (backend/embedding/fulltext.py)."""
    fulltext.remove(database, list(database.scalars(select(Chunk.id).where(Chunk.file_id == file_id))))
    database.execute(delete(Chunk).where(Chunk.file_id == file_id))

class FilePipeline:

    def __init__(
        self, embeddings: EmbeddingStore | None = None,
        sessions: sessionmaker[Session] = session,
        excluded_folders: tuple[Path, ...] = (), stable_seconds: float = 2,
        watch_root: Path | None = None,
        watch_roots: Iterable[Path] = (),
        watched_files: Iterable[Path] = (),
    ) -> None:
        self.embeddings: EmbeddingStore = embeddings or EmbeddingStore()
        self.sessions: sessionmaker[Session] = sessions
        self.excluded_folders: tuple[Path, ...] = excluded_folders
        self.stable_seconds: float = stable_seconds

        initial_roots: list[Path] = list(watch_roots)
        if watch_root is not None:
            initial_roots.insert(0, watch_root)
        initial_files: list[Path] = list(watched_files)

        self._scoped: bool = bool(initial_roots or initial_files)
        self.watch_roots: tuple[Path, ...] = ()
        self.watched_files: tuple[Path, ...] = ()
        self._watched_file_set: frozenset[Path] = frozenset()
        self.ignores: dict[Path, IgnoreMatcher] = {}
        if self._scoped:
            self.set_watch_targets(initial_roots, initial_files)

        self._lock: LockType = Lock()

        with sessions() as database:
            initialize_database(database.get_bind())


    @property
    def is_scoped(self) -> bool:
        return self._scoped


    @property
    def watch_root(self) -> Path | None:
        return self.watch_roots[0] if self.watch_roots else None


    @property
    def ignore(self) -> IgnoreMatcher | None:
        return self.ignores.get(self.watch_roots[0]) if self.watch_roots else None


    def set_watch_targets(
        self, roots: Iterable[Path] = (), files: Iterable[Path] = (),
    ) -> None:
        unique_roots: list[Path] = []
        seen_roots: set[Path] = set()
        for root in roots:
            resolved = root.resolve()
            if resolved not in seen_roots:
                seen_roots.add(resolved)
                unique_roots.append(resolved)

        unique_files: list[Path] = []
        seen_files: set[Path] = set()
        for file_path in files:
            resolved = file_path.resolve()
            if resolved not in seen_files:
                seen_files.add(resolved)
                unique_files.append(resolved)

        previous = self.ignores
        self.ignores = {
            root: previous[root] if root in previous else IgnoreMatcher(root)
            for root in unique_roots
        }
        self.watch_roots = tuple(unique_roots)
        self.watched_files = tuple(unique_files)
        self._watched_file_set = frozenset(unique_files)
        self._scoped = True


    def set_watch_root(self, watch_root: Path) -> None:
        resolved: Path = watch_root.resolve()
        if self._scoped and self.watch_roots == (resolved,):
            return
        self.set_watch_targets(roots=(resolved,), files=self.watched_files)


    def clear_ignore_caches(self) -> None:
        for matcher in self.ignores.values():
            matcher.clear()


    def root_for(self, path: Path) -> Path | None:
        resolved: Path = path.resolve()
        matches = [root for root in self.watch_roots if resolved.is_relative_to(root)]
        return max(matches, key=lambda root: len(root.parts)) if matches else None


    def is_supported(self, path: Path) -> bool:
        if not self._scoped:
            return is_supported_file(path, self.excluded_folders)
        if not is_valid_document_name(path):
            return False
        resolved: Path = path.resolve()
        if any(resolved == folder.resolve() or folder.resolve() in resolved.parents
               for folder in self.excluded_folders):
            return False
        if resolved in self._watched_file_set:
            return not path.name.startswith(".")
        root = self.root_for(resolved)
        if root is None:
            return False
        return is_supported_file(resolved, self.excluded_folders, self.ignores[root])


    def tracked_paths(self) -> set[str]:
        with self.sessions() as database:
            return set(database.scalars(select(File.path)))


    def iter_watch_files(self, directory: Path) -> list[Path]:
        root: Path = directory.resolve()
        if not root.is_dir():
            return []
        owner = self.root_for(root)
        matcher: IgnoreMatcher | None = self.ignores.get(owner) if owner is not None else self.ignore
        found: list[Path] = []
        for current, dirnames, filenames in os.walk(root):
            current_path: Path = Path(current)
            dirnames[:] = sorted(
                name for name in dirnames
                if not is_excluded_directory(current_path / name, self.excluded_folders, matcher)
            )
            for filename in sorted(filenames):
                candidate: Path = current_path / filename
                if self.is_supported(candidate):
                    found.append(candidate)
        return found


    def iter_all_watch_files(self) -> list[Path]:
        found: list[Path] = []
        seen: set[Path] = set()
        for root in self.watch_roots:
            for candidate in self.iter_watch_files(root):
                resolved = candidate.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    found.append(candidate)
        for file_path in self.watched_files:
            resolved = file_path.resolve()
            if resolved not in seen and resolved.is_file() and self.is_supported(resolved):
                seen.add(resolved)
                found.append(resolved)
        return found


    def iter_ignored_entries(
        self, root: Path | None = None, *, limit: int = 500,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Supported files and directories currently excluded by `.coreignore` or `.gitignore`.

        Ignored directories are returned as a single directory entry without descending into
        them, so large ignored trees (`target/`, `dist/`, `assets/`) stay fast and readable.
        Default exclusions (`.git`, `.venv`, `__pycache__`, `node_modules`, hidden entries)
        are never walked or listed.
        """
        targets: tuple[Path, ...] = (root.resolve(),) if root is not None else self.watch_roots
        items: list[dict[str, Any]] = []
        seen: set[Path] = set()

        def source_label(kind: str) -> str:
            if kind == "coreignore":
                return COREIGNORE_NAME
            if kind == "gitignore":
                return GITIGNORE_NAME
            return ".git/info/exclude"

        for watch_root in targets:
            if not watch_root.is_dir():
                continue
            matcher: IgnoreMatcher = self.ignores.get(watch_root) or IgnoreMatcher(watch_root)
            for current, dirnames, filenames in os.walk(watch_root):
                current_path = Path(current)
                next_dirs: list[str] = []
                for name in sorted(dirnames):
                    if name in EXCLUDED_NAMES or name.startswith("."):
                        continue
                    candidate_dir = current_path / name
                    resolved_dir = candidate_dir.resolve()
                    if any(resolved_dir == folder.resolve() or folder.resolve() in resolved_dir.parents
                           for folder in self.excluded_folders):
                        continue
                    match = matcher.explain_ignored(resolved_dir, is_dir=True)
                    if match is not None:
                        if resolved_dir not in seen:
                            seen.add(resolved_dir)
                            items.append({
                                "path": str(resolved_dir),
                                "root": str(watch_root),
                                "relativePath": resolved_dir.relative_to(watch_root).as_posix(),
                                "name": resolved_dir.name,
                                "kind": "dir",
                                "source": source_label(match.source_kind),
                                "sourcePath": str(match.source_file),
                                "pattern": match.pattern,
                                "line": match.line_number,
                            })
                            if len(items) >= limit:
                                return items, True
                        continue
                    next_dirs.append(name)
                dirnames[:] = next_dirs

                for filename in sorted(filenames):
                    if filename.startswith("."):
                        continue
                    candidate = current_path / filename
                    if not is_valid_document_name(candidate):
                        continue
                    resolved = candidate.resolve()
                    if resolved in self._watched_file_set or resolved in seen:
                        continue
                    if any(resolved == folder.resolve() or folder.resolve() in resolved.parents
                           for folder in self.excluded_folders):
                        continue
                    match = matcher.explain_ignored(resolved, is_dir=False)
                    if match is not None:
                        seen.add(resolved)
                        items.append({
                            "path": str(resolved),
                            "root": str(watch_root),
                            "relativePath": resolved.relative_to(watch_root).as_posix(),
                            "name": resolved.name,
                            "kind": "file",
                            "source": source_label(match.source_kind),
                            "sourcePath": str(match.source_file),
                            "pattern": match.pattern,
                            "line": match.line_number,
                        })
                        if len(items) >= limit:
                            return items, True
        return items, False


    def mark_queued(self, paths: list[Path]) -> int:
        """Pending rows for queued files not in the database yet; the hash is filled in when processed."""
        if not paths:
            return 0
        with self._lock:
            known: set[str] = self.tracked_paths()
            # disk_path (a system call) only for paths not already known as spelled.
            new: list[str] = sorted({str(disk_path(path)) for path in paths if str(path) not in known} - known)
            if new:
                with self.sessions.begin() as database:
                    database.add_all(File(path=path, hash="", index_status="pending") for path in new)
            return len(new)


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
                # A queued row (mark_queued) has no hash yet: still new for document links.
                is_new: bool = file is None or not file.hash
                if file is None:
                    file = File(path=str(path), hash=digest)
                    database.add(file)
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
                _drop_chunks(database, file_id)
                rows: list[Chunk] = [Chunk(
                    file_id=file_id, chunk_index=i, page=chunk.page, heading=chunk.heading,
                    section_index=chunk.section_index, start_char=chunk.start_char, end_char=chunk.end_char,
                ) for i, chunk in enumerate(chunks)]
                database.add_all(rows)
                database.flush()
                chunk_ids: list[int] = [row.id for row in rows]
                fulltext.write(database, zip(chunk_ids, (chunk.text for chunk in chunks)))


            self.embeddings.replace(file_id, digest, chunk_ids, vectors, file_vector)
            self.embeddings.persist()
            if hash_file(path) != digest:
                raise FileChanged("File changed while saving indexes")

            # Mark indexed after both indexes are saved.
            with self.sessions.begin() as database:
                database.get(File, file_id).index_status = "indexed"
                # Changed files may fall below the candidate threshold entirely.
                database.execute(delete(Link).where(Link.created_by == "AI", Link.decision != "rejected",
                    or_((Link.source_id == file_id) & (Link.source_hash != digest),
                        (Link.target_id == file_id) & (Link.target_hash != digest))))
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
            present: File | None = database.scalar(select(File).where(File.path == str(path)))
            # A queued row (mark_queued, no hash yet) gives way to the moved file's record.
            if present is not None and present.hash:
                return None
            queued_id: int | None = present.id if present is not None else None
            candidates: list[File] = [file for file in database.scalars(select(File).where(
                File.hash == digest, File.index_status == "indexed"
            )) if not exists_as_spelled(Path(file.path)) and Path(file.path).suffix.lower() == path.suffix.lower()]
        if len(candidates) != 1:
            return None
        file: File = candidates[0]
        if not self.embeddings.contains(file.id, digest):
            return None
        return self._relocate(file.id, Path(file.path), path, digest, replace=queued_id)


    def _relocate(
        self, file_id: int, source: Path, destination: Path, digest: str, replace: int | None = None,
    ) -> dict[str, Any]:
        if exists_as_spelled(source) or hash_file(destination) != digest:
            raise FileChanged("File changed while moving")
        with self.sessions.begin() as database:
            if replace is not None:
                database.execute(delete(File).where(File.id == replace))
                database.flush()
            file: File = database.get(File, file_id)
            file.path = str(destination)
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
                _drop_chunks(database, file_id)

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
                _drop_chunks(database, file_id)
                database.execute(delete(Link).where(or_(Link.source_id == file_id, Link.target_id == file_id)))
                database.execute(delete(File).where(File.id == file_id))
            return {**info, "status": "deleted"}
        except Exception as error:
            return {**info, "status": "retry", "error": str(error)}


    def backfill_fulltext(self, stop: Any = None) -> int:
        """Keyword-index the chunks of files indexed before the keyword tables existed (or whose
        rows are missing): re-read each unchanged file once, like search does for chunk text."""
        with self.sessions() as database:
            if not fulltext.ready(database) and not fulltext.has_texts(database):
                return 0
            # A chunk is complete with its keyword rows (where FTS5 exists) and its stored text.
            have: set[int] = fulltext.text_ids(database) if fulltext.has_texts(database) else fulltext.indexed_ids(database)
            if fulltext.ready(database) and fulltext.has_texts(database):
                have &= fulltext.indexed_ids(database)
            missing: list[int] = sorted({file_id for chunk_id, file_id in database.execute(
                select(Chunk.id, Chunk.file_id).join(File, File.id == Chunk.file_id)
                .where(File.index_status == "indexed")) if chunk_id not in have})
        done = 0
        for file_id in missing:
            if stop is not None and stop.is_set():
                break
            with self._lock:
                try:
                    with self.sessions() as database:
                        file: File | None = database.get(File, file_id)
                        if file is None or file.index_status != "indexed":
                            continue
                        chunks = list(database.scalars(select(Chunk).where(Chunk.file_id == file_id)))
                        path, digest = Path(file.path), file.hash
                    if not path.is_file() or hash_file(path) != digest:
                        continue  # changed: the watcher re-indexes it (and writes its keyword rows)
                    document: Document = read_document(path)
                    texts: list[tuple[int, str]] = []
                    for chunk in chunks:
                        if (chunk.section_index is None or chunk.start_char is None or chunk.end_char is None
                                or not 0 <= chunk.section_index < len(document.sections)):
                            continue
                        texts.append((chunk.id, document.sections[chunk.section_index].text[chunk.start_char:chunk.end_char]))
                    with self.sessions.begin() as database:
                        fulltext.remove(database, [chunk.id for chunk in chunks])
                        fulltext.write(database, texts)
                    done += 1
                except Exception as error:  # one unreadable file does not stop the rest
                    print(f"Keyword backfill skipped {file_id}: {error}", file=sys.stderr)
        return done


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
