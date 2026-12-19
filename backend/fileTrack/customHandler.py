from _thread import LockType
from collections.abc import Callable
from pathlib import Path
from threading import Lock, Timer
from time import monotonic
from typing import Any

from watchdog.events import FileCreatedEvent, FileDeletedEvent, FileMovedEvent, FileSystemEvent, FileSystemEventHandler

if not __package__:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.activity.intake import record_file_event
from backend.fileTrack.pipeline import FilePipeline, exists_as_spelled, is_ignore_file


# A large first scan (thousands of files, OCR on images) runs in short batches: between them the
# processing lock is free, so adding or removing a location or changing ignore rules does not
# wait for the whole scan. Unprocessed paths go back to the front of the buffer.
BATCH_SECONDS: float = 1.0
BATCH_GAP: float = 0.05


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
        self._ignore_dirty: bool = False


    def record_and_print(self, info: dict[str, Any]) -> None:
        try:
            record_file_event(self.pipeline.sessions, info)
        except Exception as error:
            print(f"Could not record the file event: {error}", flush=True)
        print(info, flush=True)


    def _schedule_locked(self, delay: float | None = None) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._generation += 1
        self._timer = Timer(self.buffer_seconds if delay is None else delay, self.flush, args=(self._generation,))
        self._timer.daemon = True
        self._timer.start()


    def _reconcile_locked(self, root: Path | None) -> tuple[list[dict[str, Any]], list[Path]]:
        self.pipeline.clear_ignore_caches()
        tracked: set[str] = self.pipeline.tracked_paths()
        removed: list[dict[str, Any]] = []
        for path_string in sorted(tracked):
            path: Path = Path(path_string)
            resolved: Path = path.resolve()
            if (root is None or resolved.is_relative_to(root)) and not self.pipeline.is_supported(resolved):
                info: dict[str, Any] = self.pipeline.remove(path)
                self.on_result(info)
                removed.append(info)
                if info["status"] == "deleted":
                    tracked.discard(path_string)
        added: list[Path] = []
        candidates: list[Path] = (
            self.pipeline.iter_watch_files(root) if root is not None else self.pipeline.iter_all_watch_files()
        )
        for candidate in candidates:
            if str(candidate.resolve()) not in tracked:
                added.append(candidate)
        return removed, added


    def reconcile(
        self, directory: Path | None = None, *, queue_new: bool = True,
    ) -> tuple[list[dict[str, Any]], list[Path]]:
        """Drop indexed files now excluded or out of scope, and return untracked supported files."""
        with self._processing_lock:
            target: Path | None = directory.resolve() if directory is not None else None
            if target is None and not self.pipeline.is_scoped:
                return [], []
            removed, added = self._reconcile_locked(target)
        if queue_new:
            for path in added:
                self.dispatch(FileCreatedEvent(str(path)))
        return removed, added


    def dispatch(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            # A folder moved out of the watched tree (e.g. to the Trash) reports only itself.
            if event.event_type == "deleted":
                for path in self.pipeline.paths_under(Path(event.src_path)):
                    self.dispatch(FileDeletedEvent(str(path)))
            elif event.event_type == "moved" and self.pipeline.ignores:
                src_path = Path(event.src_path).resolve()
                dest_path = Path(event.dest_path).resolve()
                src_root = self.pipeline.root_for(src_path)
                dest_root = self.pipeline.root_for(dest_path)
                src_ignored: bool = src_root is None or self.pipeline.ignores[src_root].is_ignored(src_path, is_dir=True)
                dest_ignored: bool = dest_root is None or self.pipeline.ignores[dest_root].is_ignored(dest_path, is_dir=True)
                if not src_ignored and dest_ignored:
                    for path in self.pipeline.paths_under(src_path):
                        self.dispatch(FileDeletedEvent(str(path)))
                elif src_ignored and not dest_ignored:
                    for path in self.pipeline.iter_watch_files(dest_path):
                        self.dispatch(FileCreatedEvent(str(path)))
            return
        if event.event_type not in {"created", "modified", "deleted", "moved"}:
            return

        watch_roots = self.pipeline.watch_roots
        if (is_ignore_file(Path(event.src_path), watch_roots)
                or (event.event_type == "moved" and is_ignore_file(Path(event.dest_path), watch_roots))):
            with self._lock:
                if self._closed:
                    return
                self._ignore_dirty = True
                self._schedule_locked()
            return

        source_supported: bool = self.pipeline.is_supported(Path(event.src_path))
        destination_supported: bool = event.event_type == "moved" and self.pipeline.is_supported(
            Path(event.dest_path)
        )
        if not source_supported and not destination_supported:
            return

        with self._lock:
            if self._closed:
                return
            self.buffer.append(event)

            # Restart debounce after each event.
            self._schedule_locked()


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
                ignore_dirty: bool = self._ignore_dirty
                self._ignore_dirty = False
                closed: bool = self._closed

            data: list[dict[str, Any]] = []
            reconcile_added: list[Path] = []
            if ignore_dirty and self.pipeline.is_scoped:
                removed, reconcile_added = self._reconcile_locked(None)
                data.extend(removed)

            # Process each final path once.
            paths: dict[str, FileSystemEvent] = {}
            if not closed:
                for added_path in reconcile_added:
                    resolved_added: str = str(added_path.resolve())
                    paths[resolved_added] = FileCreatedEvent(resolved_added)
            for event in events:
                paths[str(Path(event.src_path).resolve())] = event
                if event.event_type == "moved":
                    destination: str = str(Path(event.dest_path).resolve())
                    paths[destination] = FileCreatedEvent(destination)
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
            work: list[tuple[str, FileSystemEvent]] = [
                (path_string, event)
                for path_string, event in sorted(paths.items(), key=lambda entry: not Path(entry[0]).exists())
                if path_string not in consumed and self.pipeline.is_supported(Path(path_string))
            ]
            # Files waiting for their turn show as pending (and a restart picks them up again).
            queued: int = self.pipeline.mark_queued([
                Path(path_string) for path_string, event in work
                if event.event_type != "modified" and Path(path_string).exists()
            ])
            if queued:
                self.on_result({"status": "queued", "count": queued, "name": "", "path": ""})

            started: float = monotonic()
            for position, (path_string, event) in enumerate(work):
                if position and monotonic() - started >= BATCH_SECONDS:
                    if not closed:
                        # The rest waits in the buffer (as plain events: moves are resolved above).
                        rest: list[FileSystemEvent] = [
                            rest_event if rest_event.event_type == "modified" and Path(rest_path).exists()
                            else FileCreatedEvent(rest_path) if Path(rest_path).exists()
                            else FileDeletedEvent(rest_path)
                            for rest_path, rest_event in work[position:]
                        ]
                        with self._lock:
                            self.buffer = rest + self.buffer
                            self._schedule_locked(BATCH_GAP)
                    # Closing: the rest stays pending in the database; recover() requeues it.
                    break
                path: Path = Path(path_string)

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
