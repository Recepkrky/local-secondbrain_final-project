from pathlib import Path
from time import sleep

from watchdog.observers import Observer
from watchdog.observers.api import BaseObserver

if __package__:
    from .customHandler import customHandler
else:
    from customHandler import customHandler


def main() -> None:
    dump_directory: Path = Path(__file__).resolve().parent / "dump"
    dump_directory.mkdir(parents=True, exist_ok=True)

    observer: BaseObserver = Observer()
    handler: customHandler = customHandler(buffer_seconds=2)
    observer.schedule(handler, str(dump_directory), recursive=True)
    observer.start()
    print(f"Watching {dump_directory}. Press Ctrl+C to stop.", flush=True)
    try:
        while True:
            sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        observer.stop()
        observer.join()
        handler.close()


if __name__ == "__main__":
    main()
