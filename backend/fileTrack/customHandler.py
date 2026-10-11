from _thread import LockType
from pathlib import Path
from threading import Lock, Timer
from typing import TypedDict

from watchdog.events import FileSystemEvent, FileSystemEventHandler


class FileMetadata(TypedDict):
    name: str
    path: str


class FileInfo(FileMetadata, total=False):
    content: str | None
    error: str


class customHandler(FileSystemEventHandler):
    def __init__(self, buffer_seconds: float = 2) -> None:
        super().__init__()
        self.buffer_seconds: float = buffer_seconds
        self.buffer: list[FileSystemEvent] = []
        self._lock: LockType = Lock()
        self._timer: Timer | None = None
        self._closed: bool = False

    def dispatch(self, event: FileSystemEvent) -> None:
        if event.is_directory or event.event_type not in {
            "created", "modified", "deleted"
        }:
            return

        with self._lock:
            if self._closed:
                return
            self.buffer.append(event)
            if self._timer is None:
                self._timer = Timer(self.buffer_seconds, self.flush)
                self._timer.daemon = True
                self._timer.start()

    def flush(self) -> list[FileInfo]:
        """Process each file/event-type pair once per fixed buffer window."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None

            events: list[FileSystemEvent] = self.buffer
            self.buffer = []
            unique_events: dict[tuple[str, str], FileSystemEvent] = {}
            for event in events:
                key: tuple[str, str] = (
                    event.event_type, str(Path(event.src_path).resolve())
                )
                unique_events[key] = event

            data: list[FileInfo] = []
            for event in unique_events.values():
                info: FileInfo | None = getattr(self, f"on_{event.event_type}")(event)
                if info is not None:
                    data.append(info)
            return data

    def close(self) -> list[FileInfo]:
        with self._lock:
            self._closed = True
        return self.flush()

    def info_creation(self, event: FileSystemEvent) -> FileInfo | None:
        if event.is_directory:
            return None

        path: Path = Path(event.src_path).resolve()
        return {"name": path.name, "path": str(path)}

    def on_created(self, event: FileSystemEvent) -> FileInfo | None:
        info: FileInfo | None = self.info_creation(event)
        if info is None:
            return None

        info["content"] = None
        try:
            info["content"] = Path(info["path"]).read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError as error:
            info["error"] = str(error)
        print(info, flush=True)
        return info

    def on_deleted(self, event: FileSystemEvent) -> FileInfo | None:
        info: FileInfo | None = self.info_creation(event)
        if info is None:
            return None

        # The file no longer exists, so its content cannot be read.
        info["content"] = None
        print(info, flush=True)
        return info

    def on_modified(self, event: FileSystemEvent) -> FileInfo | None:
        info: FileInfo | None = self.info_creation(event)
        if info is None:
            return None

        info["content"] = None
        try:
            info["content"] = Path(info["path"]).read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError as error:
            info["error"] = str(error)
        print(info, flush=True)
        return info
