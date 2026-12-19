"""UTF-8 manual notes as files in the notes folder (watched and indexed like any other file, so
chat search finds them). Only UI preferences (category, pin) live in SQLite."""
import os
import re
import tempfile
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from threading import Lock

from sqlalchemy import select

from backend.database.main import RuntimeState

LOCK = Lock()
NAME = re.compile(r"(.+)\.note\.(md|txt)")
CATEGORIES = ("Ideas", "Research", "Meetings")


def check_name(name):
    match = NAME.fullmatch(name) if isinstance(name, str) else None
    if (not match or name.startswith((".", "~", "#")) or re.search(r'[/\\\x00-\x1f]', name)
            or len(name.encode()) > 255):
        raise ValueError("Use a shorter note title without path separators or a leading dot, # or ~.")
    return match.groups()


def digest(data):
    return sha256(data).hexdigest()


def read_file(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Note unavailable. Refresh the list and try again.")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        data = stream.read(2_000_001)
        if len(data) > 2_000_000:
            raise ValueError("Notes can contain up to 2 MB of text.")
        modified = os.fstat(stream.fileno()).st_mtime
    return data, modified


def describe(path, meta):
    title, fmt = check_name(path.name)
    data, modified = read_file(path)
    body = data.decode("utf-8")
    takeaways = []
    if meta.get("version") == digest(data) and meta.get("tail"):
        tail = body[-meta["tail"]:]
        takeaways = [line[2:] for line in tail.splitlines()[3:]]
        body = body[:-meta["tail"]]
    return dict(id=path.name, title=title, format=fmt, source=str(path), body=body,
                updated=datetime.fromtimestamp(modified, timezone.utc).isoformat(),
                category=meta.get("category", "Ideas"), pinned=meta.get("pinned", False),
                takeaways=takeaways, version=digest(data))


def publish(path, data, old, version):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".core-write-", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        if old and digest(read_file(old)[0]) != version:
            raise ValueError("This note changed on disk. Copy your draft and reload before saving.")
        if path == old:
            os.replace(temp, path)
        else:
            try:
                os.link(temp, path)
            except FileExistsError:
                raise ValueError("A file with this title and format already exists.") from None
            if old:
                old.unlink()
    finally:
        temp.unlink(missing_ok=True)


def handle(root, sessions, operation, params):
    root = root.resolve()
    prefix = "note:" + digest(str(root).encode()) + ":"
    with LOCK, sessions.begin() as db:
        if operation in ("list", "count"):
            # Created on the first save, not by looking at the page.
            paths = [] if not root.is_dir() else [p for p in root.iterdir() if NAME.fullmatch(p.name)
                     and not p.name.startswith((".", "~", "#")) and not p.is_symlink() and p.is_file()]
            if operation == "count":
                return {"count": len(paths)}
            metadata = {row.key: row.value for row in db.scalars(
                select(RuntimeState).where(RuntimeState.key.startswith(prefix)))}
            notes, warnings = [], []
            for path in paths:
                try:
                    notes.append(describe(path, metadata.get(prefix + path.name, {})))
                except (OSError, ValueError) as error:
                    warnings.append(f"{path.name}: {error}")
            notes.sort(key=lambda note: note["updated"], reverse=True)
            return dict(notes=notes, warnings=warnings, folder=str(root))

        root.mkdir(parents=True, exist_ok=True)
        old = None
        version = params.get("version")
        if params.get("id") is not None:
            check_name(params["id"])
            old = root / params["id"]
            if digest(read_file(old)[0]) != version:
                raise ValueError("The file changed on disk. Reload before editing it.")
        if operation == "delete":
            if not old:
                raise ValueError("Choose a note first.")
            old.unlink()
            db.query(RuntimeState).filter_by(key=prefix + old.name).delete()
            return {"deleted": True}

        title, fmt, body = (params.get(k) for k in ("title", "format", "body"))
        category, pinned = params.get("category", "Ideas"), params.get("pinned", False)
        points = params.get("takeaways", [])
        if (not isinstance(title, str) or not title.strip() or fmt not in ("md", "txt")
                or not isinstance(body, str) or category not in CATEGORIES or type(pinned) is not bool
                or not isinstance(points, list) or not all(isinstance(p, str) and "\n" not in p for p in points)):
            raise ValueError("Invalid note title, format or content.")
        name = f"{title.strip()}.note.{fmt}"
        check_name(name)
        path = root / name
        tail = ""
        if points:
            heading = "## Key takeaways" if fmt == "md" else "Key takeaways"
            tail = "\n\n" + heading + "\n" + "\n".join("- " + p for p in points)
        data = (body + tail).encode()
        if len(data) > 2_000_000:
            raise ValueError("Notes can contain up to 2 MB of text.")
        meta = dict(category=category, pinned=pinned, version=digest(data), tail=len(tail))
        if old != path or version != meta["version"]:
            publish(path, data, old, version)
        if old and old != path:
            db.query(RuntimeState).filter_by(key=prefix + old.name).delete()
        db.merge(RuntimeState(key=prefix + name, value=meta))
        return describe(path, meta)
