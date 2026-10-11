from pathlib import Path
from threading import Lock, Timer

from watchdog.events import FileSystemEventHandler

class customHandler(FileSystemEventHandler):
    def __init__(self, buffer_seconds=2):
        super().__init__()
        self.buffer_seconds = buffer_seconds
        self.buffer = []
        self._lock = Lock()
        self._timer = None
        self._closed = False

    def dispatch(self, event):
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

    def flush(self):
        """Process each file/event-type pair once per fixed buffer window."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None

            events = self.buffer
            self.buffer = []
            unique_events = {}
            for event in events:
                key = (event.event_type, str(Path(event.src_path).resolve()))
                unique_events[key] = event

            data = []
            for event in unique_events.values():
                info = getattr(self, f"on_{event.event_type}")(event)
                if info is not None:
                    data.append(info)
            return data

    def close(self):
        with self._lock:
            self._closed = True
        return self.flush()

    def info_creation(self, event):
        if event.is_directory:
            return None

        path = Path(event.src_path).resolve()
        return {"name": path.name, "path": str(path)}

    def on_created(self, event):
        info = self.info_creation(event)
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

    def on_deleted(self, event):
        info = self.info_creation(event)
        if info is None:
            return None

        # The file no longer exists, so its content cannot be read.
        info["content"] = None
        print(info, flush=True)
        return info

    def on_modified(self, event):
        info = self.info_creation(event)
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
