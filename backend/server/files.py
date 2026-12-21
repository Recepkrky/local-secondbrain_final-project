"""Read-only browsing and bounded previews inside the user's watched locations."""
import base64
import os
import stat
from pathlib import Path

from sqlalchemy import select, text

from backend.database.main import File

PAGE_SIZE = 200
TEXT_LIMIT = 1_000_000
MEDIA_LIMIT = 8_000_000
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp"}


class BrowseError(ValueError):
    pass


class FileBrowser:
    def __init__(self, sessions, roots, files):
        self.sessions = sessions
        self.roots = list(dict.fromkeys(Path(p).resolve() for p in roots))
        self.files = list(dict.fromkeys(Path(p).resolve() for p in files))

    def allowed(self, path):
        return path in self.files or any(path == root or path.is_relative_to(root) for root in self.roots)

    def resolve(self, value):
        if not isinstance(value, str) or not value or "\0" in value:
            raise BrowseError("Choose a file or folder from a watched location.")
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise BrowseError("The file path must be absolute.")
        path = path.resolve()
        if not self.allowed(path):
            raise BrowseError("This path is outside your watched locations.")
        return path

    def entry(self, path):
        try:
            resolved = path.resolve()
            available = self.allowed(resolved) and resolved.exists()
            kind = "directory" if resolved.is_dir() else "file"
            if available:
                mode = resolved.stat().st_mode
                available = stat.S_ISDIR(mode) or stat.S_ISREG(mode)
            return dict(name=path.name, path=str(path), kind=kind, available=available,
                        symlink=path.is_symlink())
        except (OSError, ValueError, RuntimeError):
            return dict(name=path.name, path=str(path), kind="file", available=False, symlink=path.is_symlink())

    def browse(self, params):
        raw = params.get("path")
        offset = params.get("offset", 0)
        if type(offset) is not int or offset < 0:
            raise BrowseError("The folder offset must be a nonnegative integer.")
        query = params.get("query", "")
        if not isinstance(query, str) or len(query) > 500:
            raise BrowseError("Search must be text of at most 500 characters.")
        path = self.resolve(raw) if raw is not None else None
        if path is None:
            candidates = list(dict.fromkeys([*self.roots, *self.files]))
            crumbs = []
            parent = None
        else:
            if not any(path == root or path.is_relative_to(root) for root in self.roots):
                raise BrowseError("This location is a tracked file, not a watched folder.")
            if not path.is_dir():
                raise BrowseError("This folder is no longer available. Return to Watched locations or refresh.")
            candidates = list(path.iterdir())
            root = max((r for r in self.roots if path == r or path.is_relative_to(r)), key=lambda r: len(r.parts))
            crumbs = [dict(name=root.name, path=str(root))]
            cursor = root
            for part in path.relative_to(root).parts:
                cursor = cursor / part
                crumbs.append(dict(name=part, path=str(cursor)))
            parent = str(path.parent) if path != root else None
        entries = [self.entry(p) for p in candidates if query.casefold() in p.name.casefold()]
        entries.sort(key=lambda e: (e["kind"] != "directory", e["name"].casefold(), e["name"]))
        return dict(path=str(path) if path else None, parent=parent, breadcrumbs=crumbs,
                    entries=entries[offset:offset + PAGE_SIZE], total=len(entries),
                    nextOffset=offset + PAGE_SIZE if offset + PAGE_SIZE < len(entries) else None)

    def preview(self, params):
        path = self.resolve(params.get("path"))
        # Do not follow a final symlink swapped in after validation, or block on a special file.
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(descriptor, "rb") as source:
            details = os.fstat(source.fileno())
            if not stat.S_ISREG(details.st_mode):
                raise BrowseError("Only regular files can be previewed.")
            suffix = path.suffix.lower()
            mime = IMAGE_TYPES.get(suffix) or ("application/pdf" if suffix == ".pdf" else None)
            limit = MEDIA_LIMIT if mime else TEXT_LIMIT
            content = source.read(limit + 1)
        base = dict(path=str(path), name=path.name, size=details.st_size, truncated=len(content) > limit)
        if mime and len(content) <= limit:
            return dict(base, kind="pdf" if suffix == ".pdf" else "image",
                        url=f"data:{mime};base64," + base64.b64encode(content).decode("ascii"), text="")
        raw = content[:limit]
        try:
            decoded = raw.decode("utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8")
        except UnicodeDecodeError:
            decoded = None
            if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
                decoded = raw.decode("utf-16", errors="replace")
            elif len(content) > limit:
                try:
                    decoded = raw.decode("utf-8", errors="strict")
                except UnicodeDecodeError as error:
                    if error.start >= len(raw) - 3:
                        decoded = raw[:error.start].decode("utf-8")
        if not mime and decoded is not None and "\0" not in decoded:
            return dict(base, kind="markdown" if suffix in (".md", ".markdown", ".mdown") else "text",
                        text=decoded, url=None)
        # Office documents and large PDFs can use already indexed passages. Preview never runs OCR.
        with self.sessions() as db:
            file = db.scalar(select(File).where(File.path == str(path)))
            exists = db.connection().exec_driver_sql(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chunk_texts'").first()
            rows = []
            if file and exists and file.index_status == "indexed":
                from backend.fileTrack.pipeline import hash_file
                if hash_file(path) == file.hash:
                    rows = db.execute(text(
                        "SELECT t.text FROM chunk_texts t JOIN chunks c ON c.id=t.chunk_id "
                        "WHERE c.file_id=:file ORDER BY c.chunk_index LIMIT 200"), {"file": file.id}).scalars().all()
        if rows:
            extracted = "\n\n".join(rows)
            return dict(base, kind="extracted", text=extracted[:TEXT_LIMIT], url=None,
                        truncated=len(extracted) > TEXT_LIMIT or len(rows) == 200)
        return dict(base, kind="unsupported", text="", url=None,
                    message="Preview is unavailable for this format or size. Images and PDFs support up to 8 MB; other documents need indexed text.")
