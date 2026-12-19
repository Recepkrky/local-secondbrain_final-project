from collections.abc import Iterable
from pathlib import Path
from threading import Thread
from time import sleep
from typing import Any

from watchdog.observers import Observer
from watchdog.observers.api import BaseObserver
from watchdog.events import FileCreatedEvent

if __package__:
    from .customHandler import customHandler
else:
    from customHandler import customHandler

WATCH_FOLDER: Path = Path(__file__).resolve().parent / "core"


def compute_watch_schedules(
    roots: Iterable[Path], files: Iterable[Path] = (),
) -> set[tuple[Path, bool]]:
    """Minimal set of `(directory, recursive)` observer schedules covering `roots` and `files`."""
    existing_roots: list[Path] = sorted(
        {root.resolve() for root in roots if root.resolve().is_dir()},
        key=lambda path: len(path.parts),
    )
    top_roots: list[Path] = []
    for root in existing_roots:
        if any(root.is_relative_to(parent) for parent in top_roots):
            continue
        top_roots.append(root)

    schedules: set[tuple[Path, bool]] = {(root, True) for root in top_roots}
    for file_path in files:
        parent = file_path.resolve().parent
        if not parent.is_dir():
            continue
        if any(parent.is_relative_to(root) for root in top_roots):
            continue
        schedules.add((parent, False))
    return schedules


def sync_observer_watches(
    observer: BaseObserver,
    handler: customHandler,
    watches: dict[tuple[Path, bool], Any],
    roots: Iterable[Path],
    files: Iterable[Path] = (),
) -> None:
    """Update a running observer in place so its schedules match `(roots, files)`."""
    desired = compute_watch_schedules(roots, files)
    for key in list(watches):
        if key not in desired:
            observer.unschedule(watches.pop(key))
    for key in sorted(desired, key=lambda item: (not item[1], str(item[0]))):
        if key not in watches:
            directory, recursive = key
            watches[key] = observer.schedule(handler, str(directory), recursive=recursive)


def start_watching_many(
    roots: Iterable[Path],
    files: Iterable[Path],
    handler: customHandler,
) -> tuple[BaseObserver, dict[tuple[Path, bool], Any]]:
    """Watch multiple directories and individual files on one observer."""
    resolved_roots = [root.resolve() for root in roots]
    resolved_files = [file_path.resolve() for file_path in files]
    handler.pipeline.set_watch_targets(resolved_roots, resolved_files)
    observer: BaseObserver = Observer()
    watches: dict[tuple[Path, bool], Any] = {}
    sync_observer_watches(observer, handler, watches, resolved_roots, resolved_files)
    observer.start()

    # Drop indexed files no longer in scope or now ignored, then queue missing/unindexed files.
    handler.reconcile(queue_new=False)
    for path in set(handler.pipeline.recover()) | set(handler.pipeline.iter_all_watch_files()):
        if path.is_file() or not path.exists():
            handler.dispatch(FileCreatedEvent(str(path)))
    # Files indexed before keyword search existed: their keyword rows, once, in the background.
    Thread(target=handler.pipeline.backfill_fulltext, name="keyword-backfill", daemon=True).start()
    return observer, watches


def start_watching(directory: Path, handler: customHandler) -> BaseObserver:
    # Also used by tests and the stand-alone watcher; creates the single directory if missing.
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    observer, _ = start_watching_many((directory,), (), handler)
    return observer


def main() -> None:
    handler: customHandler = customHandler(buffer_seconds=2)
    observer: BaseObserver = start_watching(WATCH_FOLDER, handler)
    print(f"Watching {WATCH_FOLDER}. Press Ctrl+C to stop.", flush=True)

    try:
        while True:
            sleep(1)
    except KeyboardInterrupt:
        pass

    finally:
        # Stop observation before flushing pending events.
        observer.stop()
        observer.join()
        handler.close()


if __name__ == "__main__":
    main()
