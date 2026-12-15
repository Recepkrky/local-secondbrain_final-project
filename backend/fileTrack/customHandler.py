from _thread import LockType
from collections.abc import Callable
from pathlib import Path
from threading import Lock, Timer
from typing import Any

from watchdog.events import FileCreatedEvent, FileDeletedEvent, FileMovedEvent, FileSystemEvent, FileSystemEventHandler

if not __package__:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.activity.intake import record_file_event
from backend.fileTrack.pipeline import FilePipeline, exists_as_spelled, is_supported_file


class customHandler(FileSystemEventHandler):

    def __init__(
        self, buffer_seconds: float = 2, pipeline: FilePipeline | None = None,
        on_result: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        super().__init__()

        self.buffer_seconds: float = buffer_seconds
        self.pipeline: FilePipeline = pipeline or FilePipeline()
        # Receives each processed file's result. The stdin/stdout server records and forwards
        # it; on its own (python -m backend.fileTrack.main) the watcher records and prints it.
        self.on_result: Callable[[dict[str, Any]], None] = on_result or self.record_and_print
        self.buffer: list[FileSystemEvent] = []

        self._lock: LockType = Lock()
        self._processing_lock: LockType = Lock()

        self._timer: Timer | None = None
        self._generation: int = 0
        self._closed: bool = False


    def record_and_print(self, info: dict[str, Any]) -> None:
        try:
            record_file_event(self.pipeline.sessions, info)
        except Exception as error:
            print(f"Could not record the file event: {error}", flush=True)
        print(info, flush=True)


    def dispatch(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            # A folder moved out of the watched tree (e.g. to the Trash) reports only itself.
            if event.event_type == "deleted":
                for path in self.pipeline.paths_under(Path(event.src_path)):
                    self.dispatch(FileDeletedEvent(str(path)))
            return
        if event.event_type not in {"created", "modified", "deleted", "moved"}:
            return

        source_supported: bool = is_supported_file(Path(event.src_path), self.pipeline.excluded_folders)
        destination_supported: bool = event.event_type == "moved" and is_supported_file(
            Path(event.dest_path), self.pipeline.excluded_folders
        )
        if not source_supported and not destination_supported:
            return

        with self._lock:
            if self._closed:
                return
            self.buffer.append(event)

            # Restart debounce after each event.
            if self._timer is not None:
                self._timer.cancel()
            self._generation += 1
            self._timer = Timer(self.buffer_seconds, self.flush, args=(self._generation,))
            self._timer.daemon = True
            self._timer.start()


    def flush(self, generation: int | None = None) -> list[dict[str, Any]]:
        with self._processing_lock:
            with self._lock:
                # Ignore callbacks from cancelled timers.
                if generation is not None and generation != self._generation:
                    return []

                if self._timer is not None:
                    self._timer.cancel()
                    self._timer = None

                self._generation += 1
                events: list[FileSystemEvent] = self.buffer
                self.buffer = []


            # Process each final path once.
            paths: dict[str, FileSystemEvent] = {}
            for event in events:
                paths[str(Path(event.src_path).resolve())] = event
                if event.event_type == "moved":
                    destination: str = str(Path(event.dest_path).resolve())
                    paths[destination] = FileCreatedEvent(destination)


            data: list[dict[str, Any]] = []
            moves: dict[str, str] = {
                str(Path(event.src_path).resolve()): str(Path(event.dest_path).resolve())
                for event in events if event.event_type == "moved"
            }
            consumed: set[str] = set()
            destinations: set[str] = set(moves.values())
            for source, destination in moves.items():
                if source in destinations:
                    continue
                chain: set[str] = {source}
                while destination in moves and destination not in chain:
                    chain.add(destination)
                    destination = moves[destination]
                if destination in chain or exists_as_spelled(Path(source)) or not Path(destination).exists():
                    continue
                info = self.on_moved(FileMovedEvent(source, destination))
                if info is not None:
                    data.append(info)
                consumed.update({part for part in chain if not exists_as_spelled(Path(part))} | {destination})

            # New paths must be handled before deletions to recognize missed move events.
            for path_string, event in sorted(paths.items(), key=lambda entry: not Path(entry[0]).exists()):
                if path_string in consumed:
                    continue
                path: Path = Path(path_string)
                if not is_supported_file(path, self.pipeline.excluded_folders):
                    continue

                if not path.exists():
                    info: dict[str, Any] | None = self.on_deleted(event)
                elif event.event_type == "modified":
                    info = self.on_modified(event)
                else:
                    info = self.on_created(FileCreatedEvent(path_string))
                if info is not None:
                    data.append(info)

            return data


    def close(self) -> list[dict[str, Any]]:
        with self._lock:
            self._closed = True

        return self.flush()


    def info_creation(self, event: FileSystemEvent) -> dict[str, Any] | None:
        if event.is_directory:
            return None
        path: Path = Path(event.src_path).resolve()
        return {"name": path.name, "path": str(path)}


    def on_created(self, event: FileSystemEvent) -> dict[str, Any] | None:
        if self.info_creation(event) is None:
            return None

        info: dict[str, Any] = self.pipeline.process(Path(event.src_path))
        if info["status"] == "retry":
            self.dispatch(FileCreatedEvent(event.src_path))

        self.on_result(info)
        return info


    def on_modified(self, event: FileSystemEvent) -> dict[str, Any] | None:
        return self.on_created(event)


    def on_moved(self, event: FileSystemEvent) -> dict[str, Any] | None:
        if self.info_creation(event) is None:
            return None
        info: dict[str, Any] = self.pipeline.move(Path(event.src_path), Path(event.dest_path))
        if info["status"] == "retry":
            self.dispatch(event)
        self.on_result(info)
        return info


    def on_deleted(self, event: FileSystemEvent) -> dict[str, Any] | None:
        if self.info_creation(event) is None:
            return None

        info: dict[str, Any] = self.pipeline.remove(Path(event.src_path))
        if info["status"] == "retry":
            self.dispatch(FileCreatedEvent(event.src_path))

        self.on_result(info)
        return info
