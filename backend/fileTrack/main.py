from pathlib import Path
from time import sleep

from watchdog.observers import Observer
from watchdog.observers.api import BaseObserver
from watchdog.events import FileCreatedEvent

if __package__:
    from .customHandler import customHandler
else:
    from customHandler import customHandler

WATCH_FOLDER: Path = Path(__file__).resolve().parent / "core"


def start_watching(directory: Path, handler: customHandler) -> BaseObserver:
    # Also used by the stdin/stdout server (backend/server), which runs the watcher in a thread.
    directory.mkdir(parents=True, exist_ok=True)
    observer: BaseObserver = Observer()
    observer.schedule(handler, str(directory), recursive=True)
    observer.start()

    # Files changed, added or deleted while nothing was watching.
    for path in set(handler.pipeline.recover()) | set(directory.rglob("*")):
        if path.is_file() or not path.exists():
            handler.dispatch(FileCreatedEvent(str(path)))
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
