"""The Python backend of the desktop app: JSON lines over stdin and stdout.

Run from the project root:  python -m backend.server.main
The Tauri app (desktop/) starts this process and talks to it. The protocol is in
backend/server/README.md; python -m backend.server.client sends requests by hand.
"""

import argparse
import hashlib
import json
import os
import signal
import sys
import tempfile
import time as time_mod
import traceback
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import BoundedSemaphore, Event, Lock, Thread
from typing import Any, TextIO

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, aliased, sessionmaker

from backend.activity.desktop.tracker import ActivityTracker, load_source
from backend.activity.desktop.media import MediaSpan, MediaTracker, parse_player_info
from backend.activity.desktop.spans import FocusSpan
from backend.context import queries as context_queries
from backend.context.job import ContextJob
from backend.server import chats
from backend.server.jobs import Queue, Schedule, USER, LINK, ASSIST
from backend.server import notifications, reminders as reminder_store
from backend.insights import plan as insights_plan, signals as insights_signals, store as insights_store
from backend.database.main import Link, LinkRequest, RuntimeState
from backend.AI import background, tools
from backend.database.main import DATABASE_PATH, BrowserResource, Chunk, File, initialize_database
from backend.server.history import (
    local_time, record_file_event, record_media_span, record_span, recent_file_events, recent_media_spans, recent_spans,
)

NOTES_FOLDER: Path = Path(os.environ.get("CORE_NOTES_DIR", "~/Documents/Core/Notes")).expanduser()
PROTOCOL_VERSION: int = 1
WORKERS: int = 2
MAX_PENDING: int = 16  # requests waiting or running; more are answered with "busy"
MAX_RESULTS: int = 50
MAX_LIMIT: int = 500
MAX_FILES: int = 1000  # per files.list page
MAX_IGNORE_BYTES: int = 100_000
WATCH_PATHS_KEY: str = "watch_paths"


def log(message: str) -> None:
    print(f"server: {message}", file=sys.stderr, flush=True)


class RequestError(Exception):
    def __init__(self, code: str, message: str, request_id: Any = None) -> None:
        super().__init__(message)
        self.code: str = code
        self.request_id: Any = request_id


class Output:
    """The only writer of the protocol stream: one JSON message per line."""

    def __init__(self, stream: TextIO) -> None:
        self.stream: TextIO = stream
        self._lock: Lock = Lock()
        self._broken: bool = False


    def send(self, message: dict[str, Any]) -> None:
        line: str = json.dumps(message, ensure_ascii=False, default=str)
        with self._lock:
            if self._broken:
                return
            try:
                self.stream.write(line + "\n")
                self.stream.flush()
            except (OSError, ValueError):
                # The app is gone; stdin reaches end of file next and the server stops.
                self._broken = True


    def result(self, request_id: Any, result: Any) -> None:
        self.send({"id": request_id, "result": result})


    def error(self, request_id: Any, code: str, message: str) -> None:
        self.send({"id": request_id, "error": {"code": code, "message": message}})


    def event(self, name: str, data: dict[str, Any]) -> None:
        self.send({"event": name, "data": data})


def parse_request(line: str) -> tuple[Any, str, dict[str, Any]]:
    try:
        message: Any = json.loads(line)
    except json.JSONDecodeError as error:
        raise RequestError("parse_error", f"not valid JSON: {error}")
    if not isinstance(message, dict):
        raise RequestError("invalid_request", "a request is a JSON object")

    request_id: Any = message.get("id")
    if isinstance(request_id, bool) or not isinstance(request_id, (int, str)):
        raise RequestError("invalid_request", "id must be a number or a string")
    method: Any = message.get("method")
    if not isinstance(method, str):
        raise RequestError("invalid_request", "method must be a string", request_id)
    params: Any = message.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise RequestError("invalid_params", "params must be an object", request_id)
    return request_id, method, params


def count_param(params: dict[str, Any], name: str, default: int, maximum: int, minimum: int = 1) -> int:
    value: Any = params.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise RequestError("invalid_params", f"{name} must be a whole number from {minimum} to {maximum}")
    return value


def indexed_file(file: File, chunks: int) -> dict[str, Any]:
    # Size and modification time come from the disk; both are null if the file is gone.
    try:
        stat: os.stat_result | None = os.stat(file.path)
    except OSError:
        stat = None
    return {
        "id": file.id, "path": file.path, "name": Path(file.path).name, "status": file.index_status,
        "chunks": chunks, "error": file.last_error,
        "size": stat.st_size if stat else None,
        "modified_at": datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(timespec="seconds")
        if stat else None,
    }


def recorder_lock(database: Path) -> tuple[TextIO | None, str | None]:
    """Only one backend per database may record (watch files, track windows and media): two of
    them, say the app's and one started in a terminal, would write every span twice.

    Returns (the open lock file, None) to this process, or (None, why not) when another backend
    holds it. The lock is the operating system's (flock): it goes away with the process, even
    after a crash. Without flock (Windows) every backend records."""
    try:
        import fcntl
    except ImportError:
        return None, None
    name: str = hashlib.sha256(str(database.resolve()).encode()).hexdigest()[:16]
    handle: TextIO = open(Path(tempfile.gettempdir()) / f"core-recorder-{name}.lock", "a+", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.seek(0)
        holder: str = handle.read().strip()
        handle.close()
        return None, f"another Core backend{f' (pid {holder})' if holder else ''} is already recording to this database"
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    return handle, None


def watch_root_problem(folder: Path) -> str | None:
    """Why a folder is too broad, or holds system or application data, to watch; None when it is fine.
    The home folder itself would bring in ~/Library (caches, app data) and everything else."""
    folder = folder.resolve()
    home = Path.home().resolve()
    if folder.parent == folder:
        return "Cannot watch the filesystem root"
    if folder == home or home.is_relative_to(folder):
        return "Cannot watch your whole home folder or a folder that contains it; choose a folder inside it"
    system = [home / "Library", *(Path(name) for name in (
        "/System", "/Library", "/Applications", "/usr", "/bin", "/sbin", "/etc", "/proc", "/sys", "/dev"))]
    for place in system:
        if folder == place or folder.is_relative_to(place):
            return f"{place} holds system or application data, not your documents"
    return None


def load_watch_paths(sessions: sessionmaker[Session], default_folder: Path) -> tuple[list[Path], list[Path]]:
    """Read saved watched folders and files from `runtime_state`, seeding the default on first run."""
    with sessions() as database:
        row = database.get(RuntimeState, WATCH_PATHS_KEY)
        saved = row.value if row is not None else None
    if isinstance(saved, list):
        roots: list[Path] = []
        files: list[Path] = []
        for entry in saved:
            if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
                continue
            path = Path(entry["path"]).expanduser().resolve()
            if entry.get("kind") == "file":
                files.append(path)
            elif entry.get("kind") == "dir":
                roots.append(path)
        return list(dict.fromkeys(roots)), list(dict.fromkeys(files))
    default_resolved = default_folder.resolve()
    default_resolved.mkdir(parents=True, exist_ok=True)
    return [default_resolved], []


def save_watch_paths(sessions: sessionmaker[Session], roots: list[Path], files: list[Path]) -> None:
    payload = (
        [{"path": str(root.resolve()), "kind": "dir"} for root in roots]
        + [{"path": str(file_path.resolve()), "kind": "file"} for file_path in files]
    )
    with sessions.begin() as database:
        database.merge(RuntimeState(key=WATCH_PATHS_KEY, value=payload))


class Watcher:
    """The file watcher (backend/fileTrack) in this process instead of its own command."""

    def __init__(
        self,
        folder: Path | Iterable[Path],
        pipeline: Any,
        on_result: Callable[[dict[str, Any]], None],
        files: Iterable[Path] = (),
    ) -> None:
        from backend.fileTrack.customHandler import customHandler

        initial_roots = [folder.resolve()] if isinstance(folder, Path) else [p.resolve() for p in folder]
        initial_files = [p.resolve() for p in files]
        self.roots: list[Path] = list(dict.fromkeys(initial_roots))
        self.files: list[Path] = list(dict.fromkeys(initial_files))
        self.handler: Any = customHandler(buffer_seconds=2, pipeline=pipeline, on_result=on_result)
        if self.roots or self.files or pipeline.is_scoped:
            self.handler.pipeline.set_watch_targets(self.roots, self.files)
        self.state: str = "starting"
        self.error: str | None = None
        self._observer: Any = None
        self._watches: dict[tuple[Path, bool], Any] = {}
        self._lock: Lock = Lock()
        self._thread: Thread = Thread(target=self._start, name="watcher-start", daemon=True)


    @property
    def folder(self) -> Path | None:
        with self._lock:
            return self.roots[0] if self.roots else None


    def start(self) -> None:
        # The first scan reads the index and queues every file; requests are served meanwhile.
        self._thread.start()


    def _start(self) -> None:
        from backend.fileTrack.main import start_watching_many, sync_observer_watches

        try:
            with self._lock:
                roots, files = list(self.roots), list(self.files)
            observer, watches = start_watching_many(roots, files, self.handler)
            with self._lock:
                self._observer = observer
                self._watches = watches
                if self.roots != roots or self.files != files:
                    self.handler.pipeline.set_watch_targets(self.roots, self.files)
                    sync_observer_watches(self._observer, self.handler, self._watches, self.roots, self.files)
                self.state = "running"
        except Exception as error:
            self.state, self.error = "failed", f"{type(error).__name__}: {error}"
            log(f"watcher failed: {self.error}")


    def update_targets(
        self, roots: Iterable[Path], files: Iterable[Path],
    ) -> tuple[list[dict[str, Any]], list[Path]]:
        from backend.fileTrack.main import sync_observer_watches

        resolved_roots = list(dict.fromkeys(root.resolve() for root in roots))
        resolved_files = list(dict.fromkeys(file_path.resolve() for file_path in files))
        with self._lock:
            self.roots = resolved_roots
            self.files = resolved_files
            self.handler.pipeline.set_watch_targets(self.roots, self.files)
            if self._observer is not None:
                sync_observer_watches(self._observer, self.handler, self._watches, self.roots, self.files)
        return self.handler.reconcile(queue_new=True)


    def stop(self) -> None:
        if self._thread.ident is not None:  # started
            self._thread.join()
        if self._observer is not None:
            self._observer.stop()
            self._observer.join()
        self.handler.close()
        self.state = "stopped"


    def status(self) -> dict[str, Any]:
        with self._lock:
            folders = [str(root) for root in self.roots]
            files = [str(file_path) for file_path in self.files]
        return {
            "state": self.state,
            **({"folder": folders[0]} if folders else {}),
            "folders": folders,
            "files": files,
            **({"error": self.error} if self.error else {}),
        }


class Receiver:
    """The browser extension's HTTP receiver (backend/server/http.py) on its own thread, so the
    app alone runs everything; the extension posts to http://127.0.0.1:8000/events."""

    def __init__(self, port: int, sessions: sessionmaker[Session],
                 on_capture: Callable[[dict[str, Any]], None]) -> None:
        import uvicorn

        from backend.server.http import create_app

        self.port: int = port
        # No log config: uvicorn's access log writes to stdout, which carries the protocol.
        config: Any = uvicorn.Config(create_app(sessions, on_capture), host="127.0.0.1", port=port,
                                     log_config=None, access_log=False, log_level="warning")
        self._server: Any = uvicorn.Server(config)
        self.error: str | None = None
        self._stopping: bool = False
        self._thread: Thread = Thread(target=self._run, name="receiver", daemon=True)


    def start(self) -> None:
        self._thread.start()


    def _run(self) -> None:
        try:
            self._server.run()
        except BaseException as error:  # uvicorn exits (SystemExit) when the port is taken
            if not isinstance(error, SystemExit):
                traceback.print_exc(file=sys.stderr)
        if not self._stopping:
            self.error = (f"could not listen on 127.0.0.1:{self.port}; is another receiver "
                          "(python -m backend.server) running?")
            log(f"receiver failed: {self.error}")


    def stop(self) -> None:
        self._stopping = True
        self._server.should_exit = True
        if self._thread.ident is not None:
            self._thread.join(timeout=10)


    def status(self) -> dict[str, Any]:
        if self.error:
            return {"state": "failed", "port": self.port, "error": self.error}
        state: str = ("stopped" if self._stopping else "running" if self._server.started else "starting")
        return {"state": state, "port": self.port}


class Tracking:
    """Activity tracking (backend/activity/desktop) on its own thread."""

    def __init__(self, on_span: Callable[[FocusSpan], None]) -> None:
        self.state: str = "unavailable"
        self.reason: str | None = None
        self.warnings: list[str] = []
        self.tracker: ActivityTracker | None = None
        self._stop: Event = Event()
        self._thread: Thread | None = None
        try:
            source: Any = load_source()
        except (SystemExit, ImportError) as error:  # no source for this platform yet
            self.reason = str(error)
            return
        self.warnings = source.warnings()
        self.tracker = ActivityTracker(source, on_span)
        self._thread = Thread(target=self.tracker.run, args=(self._stop,), name="activity", daemon=True)
        self.state = "starting"


    def start(self) -> None:
        if self._thread is not None:
            self._thread.start()
            self.state = "running"


    def pause(self) -> None:
        self.require().pause()
        self.state = "paused"


    def resume(self) -> None:
        self.require().resume()
        self.state = "running"


    def ongoing(self) -> datetime | None:
        """Start of the window in focus right now; it is recorded only when focus moves on."""
        if self.tracker is None or self.tracker.paused or self.state != "running":
            return None
        progress = self.tracker.builder.in_progress()
        return progress[0] if progress is not None and progress[1] == "active" else None


    def require(self) -> ActivityTracker:
        if self.tracker is None:
            raise RequestError("unavailable", f"activity tracking is not available: {self.reason}")
        return self.tracker


    @property
    def available(self) -> bool:
        return self.tracker is not None


    def stop(self) -> None:
        if self._thread is not None and self._thread.ident is not None:
            self._stop.set()
            self._thread.join()
            self.state = "stopped"


    def status(self) -> dict[str, Any]:
        status: dict[str, Any] = {"state": self.state, "warnings": self.warnings}
        return {**status, "reason": self.reason} if self.reason else status


class Media:
    """Media spans (backend/activity/desktop/media.py): what Spotify or Music plays.

    macOS delivers the players' announcements only on the main thread, so the server's
    main thread calls pump() while it waits; start() and detach() run there too.
    """

    def __init__(
        self, on_span: Callable[[MediaSpan], None], on_playing: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.state: str = "unavailable"
        self.reason: str | None = None
        self.tracker: MediaTracker | None = None
        self.listener: Any = None
        if sys.platform != "darwin":
            self.reason = "media tracking is only written for macOS so far"
            return
        try:
            from backend.activity.desktop import media_macos
        except ImportError as error:
            self.reason = str(error)
            return
        self.tracker = MediaTracker("macos", on_span, media_macos.is_running, on_playing=on_playing)
        self.listener = media_macos.MediaListener(self._announced)
        self.state = "starting"


    @property
    def available(self) -> bool:
        return self.listener is not None


    def _announced(self, app_name: str, app_id: str, info: dict[str, Any]) -> None:
        track, state = parse_player_info(info)
        self.tracker.changed(app_name, app_id, track, state)


    def start(self) -> None:
        if self.listener is not None:
            self.listener.start()
            self.state = "running"


    def pump(self, seconds: float) -> None:
        self.listener.pump(seconds)
        self.tracker.tick()


    def now(self) -> list[dict[str, Any]]:
        return self.tracker.now_playing()


    def pause(self) -> None:
        self.tracker.pause()
        self.state = "paused"


    def resume(self) -> None:
        self.tracker.resume()
        self.state = "running"


    def stop(self) -> None:
        """Save what is playing now; safe from any thread."""
        if self.tracker is not None and self.state not in ("stopped", "unavailable"):
            self.tracker.close()
            self.state = "stopped"


    def detach(self) -> None:
        if self.listener is not None:
            self.listener.stop()


    def status(self) -> dict[str, Any]:
        status: dict[str, Any] = {"state": self.state}
        return {**status, "reason": self.reason} if self.reason else status


class Server:
    def __init__(
        self, output: Output, sessions: sessionmaker[Session], search_engine: Any = None,
        workers: int = WORKERS, max_pending: int = MAX_PENDING,
    ) -> None:
        self.output: Output = output
        self.sessions: sessionmaker[Session] = sessions
        self.search_engine: Any = search_engine
        self.watcher: Watcher | None = None
        # Set when another backend records to the same database (recorder_lock).
        self.recording_elsewhere: str | None = None
        self.receiver: Receiver | None = None
        self.tracking: Tracking | None = None
        self.media: Media | None = None
        self.contexts: ContextJob | None = None  # segments and contexts (backend/context), only where recording
        self.stopped: Event = Event()
        self.jobs = Queue()
        self.link_search = None
        self._automatic = None
        self._stop_automatic = Event()
        self._schedule = None
        self._attempted = {}
        self._ignore_lock = Lock()
        self._links_pending = Event()
        # Manual notes (backend/server/notes.py): one fixed folder, not whichever location is watched first.
        self.notes_folder: Path = NOTES_FOLDER
        if sessions is not None:
            with sessions() as db:
                legacy_notes = db.get(RuntimeState, "notes:directory")
                if legacy_notes and isinstance(legacy_notes.value, str):
                    self.notes_folder = Path(legacy_notes.value)
        self.recording: bool = False
        self._now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
        self._email_generate: Callable[..., Any] | None = None
        self._insights_generate: Callable[..., Any] | None = None
        self._insights_web: Callable[[str], list[dict[str, Any]]] | None = None
        self._insights_web_provider: Callable[[], str | None] | None = None
        self._title_cache: insights_signals.TitleEmbeddingCache | None = None
        self._due_interval: float = reminder_store.DUE_CHECK_INTERVAL
        self._video_interval: float = reminder_store.VIDEO_SCAN_INTERVAL
        self._last_due_check: float = 0.0
        self._last_video_scan: float = 0.0

        self.handlers: dict[str, Callable[[dict[str, Any]], Any]] = {
            "status": self.status,
            "search": self.search,
            "chats.list": lambda _: chats.listing(self.sessions),
            "chats.begin": lambda p: chats.begin(self.sessions, p),
            "chats.rename": lambda p: chats.rename(self.sessions, p),
            "chats.page": lambda p: chats.page(self.sessions, p),
            "ask": self.ask,
            "tools.run": self.tool_request,
            "jobs.status": lambda _: self.jobs.status(),
            "jobs.cancel": lambda p: {"cancelled": self.jobs.cancel(p.get("id"))},
            "files.graph": self.file_graph,
            "files.browse": lambda p: self.browse_files(p, preview=False),
            "files.preview": lambda p: self.browse_files(p, preview=True),
            "links.list": self.links,
            "links.decide": self.decide_link,
            "links.create": self.create_link,
            "links.passages": self.link_passages,
            "activity.recent": self.recent_activity,
            "media.recent": self.recent_media,
            "media.now": self.media_now,
            "browser.recent": self.recent_browser,
            **{f"notes.{operation}": lambda params, op=operation: self.notes(op, params)
               for operation in ("list", "count", "save", "delete")},
            "settings.get": self.get_settings,
            "settings.update": self.update_settings,
            "models.list": self.list_models,
            "models.select": self.select_model,
            "files.list": self.list_files,
            "files.recent": self.recent_files,
            "files.watch.list": self.list_watch_paths,
            "files.watch.add": self.add_watch_paths,
            "files.watch.remove": self.remove_watch_path,
            "files.ignore.get": self.get_ignore,
            "files.ignore.set": self.set_ignore,
            "files.ignore.add": self.add_ignore_path,
            "files.ignore.unignore": self.unignore_path,
            "files.ignored.list": self.list_ignored_files,
            "tracking.pause": self.pause_tracking,
            "tracking.resume": self.resume_tracking,
            "contexts.list": self.list_contexts,
            "contexts.segments": self.context_segments,
            "contexts.create": lambda p: self._edit(context_queries.save_goal, None, p.get("name"), p.get("description", "")),
            "contexts.describe": lambda p: self._edit(context_queries.save_goal, self._id_param(p, "id"), None, p.get("description")),
            "contexts.delete": lambda p: self._edit(context_queries.delete_goal, self._id_param(p, "id")),
            "contexts.rename": self.rename_context,
            "contexts.confirm": self.confirm_context,
            "contexts.merge": self.merge_contexts,
            "contexts.refresh": self.refresh_contexts,
            "segments.move": self.move_segment,
            "reminders.list": self.list_reminders,
            "reminders.overdue": self.overdue_reminders,
            "reminders.create": self.create_reminder,
            "reminders.update": self.update_reminder,
            "reminders.complete": self.complete_reminder,
            "reminders.delete": self.delete_reminder,
            "reminders.import": self.import_reminders,
            "reminders.suggestions": self.list_reminder_suggestions,
            "reminders.accept": self.accept_reminder_suggestion,
            "reminders.dismiss": self.dismiss_reminder_suggestion,
            "reminders.settings.get": self.get_reminder_settings,
            "reminders.settings.set": self.set_reminder_settings,
            "insights.list": self.list_insights,
            "insights.refresh": self.refresh_insights,
            "insights.feedback": self.feedback_insight,
            "insights.dismiss": self.dismiss_insight,
            "insights.approve_web": self.approve_web_insight,
            "insights.save": self.save_insight,
            "insights.settings.get": self.get_insight_settings,
            "insights.settings.set": self.set_insight_settings,
            "insights.stats": self.insight_stats,
        }
        self._executor: ThreadPoolExecutor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="request")
        self._slots: BoundedSemaphore = BoundedSemaphore(max_pending)
        self._search_lock: Lock = Lock()
        self._close_lock: Lock = Lock()
        self._closed: bool = False


    # --- lifecycle ---

    def start(self) -> None:
        if self.watcher is not None:
            self.watcher.start()
        if self.tracking is not None:
            self.tracking.start()
        if self.media is not None:
            self.media.start()
        if self.receiver is not None:
            self.receiver.start()
        if self.contexts is not None:
            self.contexts.start()
            self._schedule = Schedule(self.sessions, self.jobs, self.contexts.review,
                                      lambda job: self.scheduled_assistance(job))
            self._links_pending.set()
        self.output.event("ready", {"protocol": PROTOCOL_VERSION, "pid": os.getpid(), **self.components()})
        if self.recording:
            self._start_reminders()
        if self.contexts is not None or self.recording:
            self._automatic = Thread(target=self._tick, daemon=True, name="opportunities")
            self._automatic.start()


    def _start_reminders(self) -> None:
        now_mono = time_mod.monotonic()
        self._last_due_check = now_mono
        self._last_video_scan = now_mono
        try:
            self.check_due_reminders(missed=True)
        except Exception:
            traceback.print_exc(file=sys.stderr)
        try:
            self.run_video_suggestions()
        except Exception:
            traceback.print_exc(file=sys.stderr)
        try:
            for capture_id in reminder_store.unprocessed_email_capture_ids(self.sessions, now=self._now()):
                self.queue_email_capture(capture_id)
        except Exception:
            traceback.print_exc(file=sys.stderr)


    def _tick(self):
        while not self._stop_automatic.wait(1):
            try:
                if self._schedule is not None:
                    self._schedule.tick()
                if (self.link_search and self.watcher and self.watcher.state == "running"
                        and self._links_pending.is_set()):
                    self._links_pending.clear()
                    self._enqueue_links()
                if self.recording:
                    now_mono = time_mod.monotonic()
                    if now_mono - self._last_due_check >= self._due_interval:
                        self._last_due_check = now_mono
                        self.check_due_reminders(missed=False)
                    if now_mono - self._last_video_scan >= self._video_interval:
                        self._last_video_scan = now_mono
                        self.run_video_suggestions()
            except Exception:
                traceback.print_exc(file=sys.stderr)

    def _enqueue_links(self):
        with self.sessions() as db:
            pending = dict(db.execute(select(LinkRequest.file_id, LinkRequest.digest)).all())
        for file_id, digest in pending.items():
            if self._attempted.get(file_id) == digest:
                continue
            def validate(job, key=file_id, version=digest):
                with self.sessions() as db:
                    request = db.get(LinkRequest, key)
                    if not request or request.digest != version:
                        return
                return background.link(job, self.sessions, self.link_search, key, version)

            queued = self.jobs.submit(f"link-{file_id}", LINK, validate)
            if queued.work is validate:
                # Cancellation or failure suppresses retries for this version until restart.
                self._attempted[file_id] = digest
                def continue_links(future, key=file_id, version=digest):
                    if future.cancelled() or future.exception() is not None:
                        return
                    result = future.result()
                    if isinstance(result, dict) and result.get("remaining"):
                        if self._attempted.get(key) == version:
                            self._attempted.pop(key, None)
                        self._links_pending.set()
                queued.future.add_done_callback(continue_links)
            else:
                # A newer version arrived during an older job. Retry once it releases the key.
                queued.future.add_done_callback(lambda _: self._links_pending.set())

    def browse_files(self, params, *, preview=False):
        from backend.server.files import BrowseError, FileBrowser
        from backend.fileTrack.main import WATCH_FOLDER
        if self.watcher is not None:
            with self.watcher._lock:
                roots, files = list(self.watcher.roots), list(self.watcher.files)
        else:
            roots, files = load_watch_paths(self.sessions, WATCH_FOLDER)
        try:
            browser = FileBrowser(self.sessions, roots, files)
            return browser.preview(params) if preview else browser.browse(params)
        except (BrowseError, OSError, RuntimeError) as error:
            raise RequestError("unavailable", str(error)) from error


    def file_graph(self, params):
        from pathlib import Path
        with self.sessions() as db:
            files = list(db.scalars(select(File).order_by(File.path)))
            ids = {f.id: f for f in files}
            edges = [e for e in db.scalars(select(Link)) if e.source_id in ids and e.target_id in ids]
            def wire(e):
                return dict(source=e.source_id, target=e.target_id, created_by=e.created_by,
                            explanation=e.explanation, decision=e.decision,
                            passages=e.source_chunk is not None and e.target_chunk is not None,
                            versions=[e.source_hash, e.target_hash])
            return dict(files=[dict(id=f.id, name=Path(f.path).name, path=f.path,
                                    status=f.index_status) for f in files],
                        blocked=[wire(e) for e in edges if e.decision == "rejected"],
                        links=[wire(e) for e in edges if e.decision != "rejected" and
                               (e.created_by == "User" or (ids[e.source_id].hash == e.source_hash and
                                                           ids[e.target_id].hash == e.target_hash))])

    def links(self, params):
        source, target = aliased(File), aliased(File)
        current = ((source.hash == Link.source_hash) & (target.hash == Link.target_hash)
                   & (source.index_status == "indexed") & (target.index_status == "indexed"))
        query = (select(Link, source.path, target.path, current.label("current"))
                 .join(source, source.id == Link.source_id).join(target, target.id == Link.target_id)
                 .where((Link.created_by == "User") | (Link.decision == "rejected") | current)
                 .order_by((Link.decision == "suggested").desc(), Link.source_id, Link.target_id).limit(200))
        with self.sessions() as db:
            return {"links": [dict(source=row.source_id, target=row.target_id, decision=row.decision, created_by=row.created_by,
                                   paths=[a, b], current=bool(fresh), explanation=row.explanation,
                                   versions=[row.source_hash, row.target_hash],
                                   chunks=[row.source_chunk, row.target_chunk])
                              for row, a, b, fresh in db.execute(query)]}

    def _requested_link(self, db, params):
        edge = db.get(Link, (self._id_param(params, "source"), self._id_param(params, "target")))
        if not edge:
            raise RequestError("invalid_params", "Unknown relationship")
        if params.get("versions") != [edge.source_hash, edge.target_hash]:
            raise RequestError("invalid_params", "The link proposal changed. Refresh the file list.")
        return edge

    def link_passages(self, params):
        if self.search_engine is None:
            raise RequestError("unavailable", "Passage retrieval is unavailable")
        with self._search_lock, self.sessions() as db:
            edge = self._requested_link(db, params)
            passages, cache = [], {}
            for key, version, chunk_id in ((edge.source_id, edge.source_hash, edge.source_chunk),
                                           (edge.target_id, edge.target_hash, edge.target_chunk)):
                file = db.get(File, key)
                chunk = db.get(Chunk, chunk_id) if chunk_id is not None else None
                if (not file or file.index_status != "indexed" or file.hash != version
                        or not chunk or chunk.file_id != key):
                    raise RequestError("unavailable", "The original indexed version is unavailable.")
                text = self.search_engine._read_chunk(file, chunk, cache)
                if not text:
                    raise RequestError("unavailable", "File changed or unavailable. Refresh the list.")
                passages.append(text[:640])
            return {"passages": passages}

    def create_link(self, params):
        a, b = sorted(self._id_param(params, key) for key in ("source", "target"))
        with self.sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            files = [db.get(File, key) for key in (a, b)]
            if a == b or any(not f or f.index_status != "indexed" for f in files):
                raise RequestError("invalid_params", "Choose two different indexed files.")
            if background.edge(db, a, b):
                raise RequestError("invalid_params", "Already linked or blocked. Refresh your files.")
            db.add(Link(source_id=a, target_id=b, created_by="User", decision="accepted",
                        source_hash=files[0].hash, target_hash=files[1].hash, explanation="Linked by you."))
        return {"created_by": "User"}

    def decide_link(self, params):
        choice = params.get("decision")
        if choice not in ("unlink", "unblock", "rejected"):
            raise RequestError("invalid_params", "Choose unlink, unblock or rejected")
        with self.sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            edge = self._requested_link(db, params)
            if (edge.decision == "rejected") != (choice == "unblock"):
                raise RequestError("invalid_params", "Relationship changed. Refresh your files.")
            if edge.created_by == "AI" and choice != "unblock":
                for key, version in ((edge.source_id, edge.source_hash), (edge.target_id, edge.target_hash)):
                    file = db.get(File, key)
                    if not file or file.index_status != "indexed" or file.hash != version:
                        raise RequestError("invalid_params", "File changed. Refresh the file list.")
            a, b = edge.source_id, edge.target_id
            key = background.validation_key(a, b)
            if choice == "rejected":
                edge.decision = choice
            else:
                db.delete(edge)
                if choice == "unlink":
                    # Suppress queued work for this version only. Either file changing reopens it.
                    db.merge(RuntimeState(key=key, value={
                        "versions": {str(i): db.get(File, i).hash for i in (a, b)}, "related": False}))
                else:
                    cached = db.get(RuntimeState, key)
                    if cached:
                        db.delete(cached)
                    db.merge(LinkRequest(file_id=a, digest=db.get(File, a).hash))
        if choice == "unblock":
            self._attempted.pop(a, None)
            self._links_pending.set()
        return {"decision": choice}

    def notes(self, operation: str, params: dict[str, Any]) -> dict[str, Any]:
        from backend.server.notes import handle
        try:
            result = handle(self.notes_folder, self.sessions, operation, params)
        except (OSError, ValueError) as exc:
            raise RequestError("invalid_params", str(exc)) from exc
        if operation == "save":
            self._watch_notes_folder()
        return result


    def _watch_notes_folder(self) -> None:
        """Notes are indexed like other files: the notes folder joins the watched locations once,
        unless a watched folder already holds it. Without a watcher (another backend records) the
        note is still saved."""
        watcher = self.watcher
        folder = self.notes_folder.resolve()
        if watcher is None or not folder.is_dir():
            return
        with self._ignore_lock:
            with watcher._lock:
                roots, files = list(watcher.roots), list(watcher.files)
            if any(folder == root or folder.is_relative_to(root) for root in roots):
                return
            roots.append(folder)
            save_watch_paths(self.sessions, roots, files)
            watcher.update_targets(roots, files)


    # --- preferences and the generation model (from Hakan's branch, 4c28e74) ---

    def get_settings(self, params: dict[str, Any]) -> dict[str, Any]:
        from backend.server import settings
        return dict(settings=settings.preferences(), initialized="preferences" in settings.read())


    def update_settings(self, params: dict[str, Any]) -> dict[str, Any]:
        from backend.server import settings
        try:
            return dict(settings=settings.update(params))
        except (ValueError, OSError) as exc:
            raise RequestError("invalid_params", str(exc)) from exc


    def list_models(self, params: dict[str, Any]) -> dict[str, Any]:
        from backend.AI import ollama, provider
        try:
            models, error = ollama.get_models(), None
        except (RuntimeError, ValueError) as exc:
            models, error = [], str(exc)
        return dict(selection=provider.get(), models=models, ollamaError=error)


    def select_model(self, params: dict[str, Any]) -> dict[str, Any]:
        from backend.AI import ollama, provider
        choice, name = params.get("provider"), params.get("model", "")
        previous = provider.get()
        if choice == "builtin":
            value = dict(provider=choice, model="")
        elif choice == "ollama" and isinstance(name, str) and any(
                m["name"] == name and m["usable"] for m in ollama.get_models()):
            value = dict(provider=choice, model=name)
        else:
            raise RequestError("invalid_params", "Select an installed local text-generation model")
        provider.save(value)
        if previous["provider"] == "ollama" and previous["model"] and previous["model"] != value["model"]:
            ollama.unload(previous["model"])  # back to the built-in model, or another one: free its memory
        return value


    def tool_request(self, params, job):
        question = params.get("query")
        approved = params.get("approvedWebQuery")
        if (not isinstance(question, str) or not question.strip() or len(question) > 1200
                or approved is not None and (not isinstance(approved, str) or len(approved) > 300)):
            raise RequestError("invalid_params", "Supply a question and optional exact approved web query")
        def retrieve(query, count):
            with self._search_lock:
                return self.search_engine.search(query, count, "chunks")
        def upcoming():
            with self.sessions() as db:
                return notifications.list_upcoming(db, self._now())
        return tools.run(job, question, retrieve, self.status, self.recent_files, approved, reminders=upcoming)

    def serve(self, stdin: TextIO) -> None:
        """Answer requests until "shutdown" or the end of stdin (the app closed it).

        Requests are read on their own thread: on macOS the main thread runs the run loop
        that delivers the media players' announcements while it waits.
        """
        self.start()
        Thread(target=self._read, args=(stdin,), name="stdin", daemon=True).start()
        try:
            while not self.stopped.is_set():
                if self.media is not None and self.media.available:
                    self.media.pump(0.5)
                else:
                    self.stopped.wait(0.5)
        finally:
            self.close()
            if self.media is not None:
                self.media.detach()


    def _read(self, stdin: TextIO) -> None:
        try:
            for line in stdin:
                if line.strip():
                    self.handle_line(line)
                if self.stopped.is_set():
                    return
        finally:
            self.stopped.set()  # end of input stops the server


    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        self._stop_automatic.set()
        if self._automatic is not None:
            self._automatic.join()
        if self.contexts is not None:
            self.contexts.stop()
        # Finish running requests, then stop the threads; the last spans and file
        # results are still recorded and sent.
        self._executor.shutdown(wait=True)
        self.jobs.close()
        if self.tracking is not None:
            self.tracking.stop()
        if self.media is not None:
            self.media.stop()
        if self.watcher is not None:
            self.watcher.stop()
        if self.receiver is not None:
            self.receiver.stop()


    # --- requests ---

    def handle_line(self, line: str) -> Future | None:
        try:
            request_id, method, params = parse_request(line)
        except RequestError as error:
            self.output.error(error.request_id, error.code, str(error))
            return None

        if method == "shutdown":
            self.close()
            self.output.result(request_id, {"stopped": True})
            self.stopped.set()
            return None
        handler: Callable[[dict[str, Any]], Any] | None = self.handlers.get(method)
        if handler is None:
            self.output.error(request_id, "unknown_method", f"unknown method: {method}")
            return None
        if method in {"jobs.cancel", "jobs.status"}:
            self.output.result(request_id, handler(params))
            done = Future()
            done.set_result(None)
            return done
        if self._closed or not self._slots.acquire(blocking=False):
            self.output.error(request_id, "busy", "too many requests are waiting; try again")
            return None
        if method in ("ask", "tools.run", "contexts.refresh", "insights.refresh", "insights.approve_web"):
            if method == "contexts.refresh":
                key = "review-manual"
            elif method == "insights.refresh":
                key = "insights-refresh"
            else:
                key = f"{method}-{request_id}"
            def work(job):
                result = handler(params, job)
                if method in ("ask", "tools.run") and params.get("messageId"):
                    return chats.save(self.sessions, params["messageId"], result)
                return result
            queued = self.jobs.submit(key, USER, work)
            # Don't occupy both RPC workers waiting for the serial inference worker.
            sent = Future()
            def respond(future):
                self._run(request_id, lambda _: future.result(), params)
                sent.set_result(None)
            queued.future.add_done_callback(respond)
            return sent
        return self._executor.submit(self._run, request_id, handler, params)


    def _run(self, request_id: Any, handler: Callable[[dict[str, Any]], Any], params: dict[str, Any]) -> None:
        try:
            self.output.result(request_id, handler(params))
        except CancelledError:
            self.output.error(request_id, "cancelled", "Job cancelled")
        except FileNotFoundError as error:
            self.output.error(request_id, "unavailable", str(error))
        except RequestError as error:
            self.output.error(request_id, error.code, str(error))
        except Exception as error:
            traceback.print_exc(file=sys.stderr)
            self.output.error(request_id, "internal_error", f"{type(error).__name__}: {error}")
        finally:
            self._slots.release()


    def components(self) -> dict[str, Any]:
        off: dict[str, Any] = {"state": "off", **({"reason": self.recording_elsewhere} if self.recording_elsewhere else {})}
        return {
            "watching": self.watcher.status() if self.watcher is not None else off,
            "tracking": self.tracking.status() if self.tracking is not None else off,
            "media": self.media.status() if self.media is not None else off,
            "browser": self.receiver.status() if self.receiver is not None else off,
            "contexts": self.contexts.status() if self.contexts is not None else off,
        }


    def status(self, params: dict[str, Any]) -> dict[str, Any]:
        with self.sessions() as database:
            files: dict[str, int] = {
                state: count for state, count in database.execute(
                    select(File.index_status, func.count()).group_by(File.index_status)
                )
            }
            chunks: int = database.scalar(select(func.count()).select_from(Chunk)) or 0
            browser: int = database.scalar(select(func.count()).select_from(BrowserResource)) or 0
        return {"files": files, "chunks": chunks, "browserResources": browser, **self.components()}


    def search(self, params: dict[str, Any]) -> dict[str, Any]:
        query: Any = params.get("query")
        if not isinstance(query, str) or not query.strip():
            raise RequestError("invalid_params", "query must be a non-empty string")
        k: int = count_param(params, "k", 5, MAX_RESULTS)
        if self.search_engine is None:
            raise RequestError("unavailable", "search is not available")

        # One search at a time: the engine reloads the index snapshot and keeps warnings.
        with self._search_lock:
            hits: list[Any] = self.search_engine.search(query, k, "files")
            warnings: list[str] = list(self.search_engine.warnings)
        return {
            "results": [{
                "file_id": hit.file_id, "path": hit.path, "name": Path(hit.path).name,
                "score": round(hit.score, 4),
                "chunk": {"id": hit.chunk_id, "index": hit.chunk_index, "page": hit.page,
                          "heading": hit.heading, "text": hit.text},
            } for hit in hits],
            "warnings": warnings,
        }


    def ask(self, params: dict[str, Any], job=None) -> dict[str, Any]:
        if "general" in params:
            raise RequestError("invalid_params", "Use files_only to choose the answer mode.")
        query: Any = params.get("query")
        if not isinstance(query, str) or not query.strip():
            raise RequestError("invalid_params", "query must be a non-empty string")
        k: int = count_param(params, "k", 5, 10)
        files_only: Any = params.get("files_only", True)
        if not isinstance(files_only, bool):
            raise RequestError("invalid_params", "files_only must be true or false")
        history: Any = params.get("history", [])
        if not isinstance(history, list) or not all(
                isinstance(turn, dict) and isinstance(turn.get("question"), str)
                and isinstance(turn.get("answer"), str) for turn in history):
            raise RequestError("invalid_params", "history must be a list of {question, answer} strings")
        turns: list[dict[str, str]] = [{"question": turn["question"], "answer": turn["answer"]} for turn in history]
        from backend.AI import llm, rag

        memory = None
        if params.get("messageId"):
            def notify(active):
                self.output.event("chat.compacting", {"messageId": params["messageId"], "active": active})
            memory = chats.Memory(self.sessions, params["messageId"], notify)
            if memory.question != query:
                raise RequestError("invalid_params", "Saved question differs from request")
            # Retrieval uses the last question. Generation gets the full budgeted memory.
            turns = [{"question": t, "answer": ""} for _, r, t in memory.rows if r == "user"][-1:]

        thinking = {"reasoning": 2048} if params.get("reasoning") is True else {}

        def generate(messages: list[dict[str, str]]) -> str:
            if job:
                job.check("Generating answer")
            return llm.generate_response(memory.prompt(messages) if memory else messages, max_tokens=rag.MAX_ANSWER_TOKENS, **thinking)

        def generate_from_files(messages: list[dict[str, str]]) -> str:
            if job:
                job.check("Generating answer")
            # RAG deliberately retries a strong match without conversation history.
            retry = turns and len(messages) == 2 and messages[0]["content"] == rag.SYSTEM_PROMPT
            prompt = memory.prompt(messages) if memory and not retry else messages
            return llm.generate_response(prompt, max_tokens=rag.MAX_ANSWER_TOKENS,
                                         temperature=rag.ANSWER_TEMPERATURE, **thinking)

        if not files_only and rag.NO_SEARCH.search(query):
            return rag.general_answer(query, generate, turns)
        if rag.INVENTORY.fullmatch(query.strip()):
            listing = self.list_files({"status": "indexed", "limit": 50})
            names = [f"- `{f['name'].replace(chr(96), chr(39))}`" for f in listing["files"]]
            text = f"Indexed files: {listing['total']}"
            if listing["total"] > len(names):
                text += " (first 50 shown, open Files for the full list)"
            return dict(answer="\n".join([text, *names]), basis="inventory", sources=[], cited=[])
        if self.search_engine is None:
            raise RequestError("unavailable", "search is not available")

        def search(question: str, count: int) -> list[Any]:
            with self._search_lock:
                return self.search_engine.search(question, count, "chunks")

        def linked(question: str, hits: Sequence[Any]) -> Any | None:
            with self._search_lock:
                return self.search_engine.linked(question, hits)

        try:
            return rag.answer(query, search, generate_from_files, k, files_only, self._embedder(), turns, linked)
        except FileNotFoundError as error:  # the GGUF model is not downloaded
            raise RequestError("unavailable", str(error)) from error


    def _embedder(self) -> Callable[[list[str]], Any] | None:
        # The search engine's embedding model, to check that an answer comes from its passages.
        embeddings: Any = getattr(self.search_engine, "embeddings", None)
        return None if embeddings is None else (lambda texts: embeddings.model.encode(texts))


    # --- contexts and segments (backend/context) ---

    @staticmethod
    def _id_param(params: dict[str, Any], name: str, required: bool = True) -> int | None:
        value: Any = params.get(name)
        if value is None and not required:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise RequestError("invalid_params", f"{name} must be a positive whole number")
        return value


    def _edit(self, edit: Callable[..., dict[str, Any]], *args: Any) -> dict[str, Any]:
        try:
            result: dict[str, Any] = edit(self.sessions, *args)
        except context_queries.EditError as error:
            raise RequestError("invalid_params", str(error)) from error
        self.output.event("contexts.updated", {"edit": edit.__name__})
        return result


    def list_contexts(self, params: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = context_queries.list_contexts(self.sessions)
        summaries = insights_store.summary_map(
            self.sessions, "context", [c["id"] for c in result.get("contexts", [])],
        )
        for ctx in result.get("contexts", []):
            if ctx["id"] in summaries:
                ctx["summary"] = summaries[ctx["id"]]
        return {**result, "job": self.components()["contexts"]}


    def context_segments(self, params: dict[str, Any]) -> dict[str, Any]:
        unassigned: Any = params.get("unassigned", False)
        if not isinstance(unassigned, bool):
            raise RequestError("invalid_params", "unassigned must be true or false")
        context_id: int | None = None if unassigned else self._id_param(params, "contextId")
        limit: int = count_param(params, "limit", 50, MAX_LIMIT)
        try:
            segments = context_queries.list_segments(self.sessions, context_id, limit)
            summaries = insights_store.summary_map(
                self.sessions, "segment", [s["id"] for s in segments],
            )
            for seg in segments:
                if seg["id"] in summaries:
                    seg["summary"] = summaries[seg["id"]]
            return {"segments": segments}
        except context_queries.EditError as error:
            raise RequestError("invalid_params", str(error)) from error


    def rename_context(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._edit(context_queries.rename_context, self._id_param(params, "id"), params.get("name"))


    def confirm_context(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._edit(context_queries.confirm_context, self._id_param(params, "id"))


    def merge_contexts(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._edit(context_queries.merge_contexts, self._id_param(params, "id"), self._id_param(params, "into"))


    def move_segment(self, params: dict[str, Any]) -> dict[str, Any]:
        if "contextId" not in params:
            raise RequestError("invalid_params", "contextId must be a context id, or null for a new context")
        return self._edit(context_queries.move_segment, self._id_param(params, "id"),
                          self._id_param(params, "contextId", required=False))


    def refresh_contexts(self, params: dict[str, Any], job) -> dict[str, Any]:
        if self.contexts is None:
            raise RequestError("unavailable", self.recording_elsewhere
                               or "segments are built only by the backend that records (it is not recording)")
        return self.contexts.run_now(job)


    def on_contexts_updated(self, result: dict[str, Any]) -> None:
        self.output.event("contexts.updated", result)

    def scheduled_assistance(self, job):
        job.check("Checking scheduled assistance")
        queued = self.queue_insights_auto() is not None
        warned = False
        if queued and self._insights_allow_optional():
            warned = notifications.review_upcoming(self.sessions, job, self._now(),
                                                   self._insights_generate or tools.structured, self._now)
        return {"queued": queued, "warned": warned}

    # --- proactive 'For you' insights (backend/insights) ---

    def _run_insight_call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except insights_store.InsightValidationError as error:
            raise RequestError("invalid_params", str(error)) from error

    def _insights_title_cache(self) -> insights_signals.TitleEmbeddingCache:
        if self._title_cache is None:
            encode = self.contexts.encode if self.contexts is not None else self._embedder()
            self._title_cache = insights_signals.TitleEmbeddingCache(encode)
        return self._title_cache

    def _insights_search_fn(self) -> Callable[[str, int], list[Any]] | None:
        if self.search_engine is None:
            return None

        def retrieve(query: str, count: int) -> list[Any]:
            with self._search_lock:
                return self.search_engine.search(query, count, "chunks")

        return retrieve

    def _insights_allow_optional(self) -> bool:
        try:
            return bool(self.jobs.resources().get("optionalAllowed", False))
        except Exception:
            return False

    def list_insights(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._run_insight_call(insights_store.list_insights, self.sessions, params)

    def feedback_insight(self, params: dict[str, Any]) -> dict[str, Any]:
        result = self._run_insight_call(insights_store.set_feedback, self.sessions, params, now=self._now())
        self.output.event("insights.updated", {"action": "feedback", "id": result["insight"]["id"]})
        return result

    def dismiss_insight(self, params: dict[str, Any]) -> dict[str, Any]:
        result = self._run_insight_call(insights_store.dismiss_insight, self.sessions, params, now=self._now())
        self.output.event("insights.updated", {"action": "dismiss", "id": result["insight"]["id"]})
        return result

    def save_insight(self, params: dict[str, Any]) -> dict[str, Any]:
        result = self._run_insight_call(
            insights_store.save_insight_as_note, self.sessions, self.notes_folder, params, now=self._now(),
        )
        self._watch_notes_folder()
        self.output.event("insights.updated", {"action": "save", "id": result["insight"]["id"]})
        return result

    def get_insight_settings(self, params: dict[str, Any]) -> dict[str, Any]:
        return insights_store.get_settings(self.sessions)

    def set_insight_settings(self, params: dict[str, Any]) -> dict[str, Any]:
        result = self._run_insight_call(insights_store.set_settings, self.sessions, params)
        self.output.event("insights.updated", {"action": "settings"})
        return result

    def insight_stats(self, params: dict[str, Any]) -> dict[str, Any]:
        return insights_store.get_stats(self.sessions)

    def refresh_insights(self, params: dict[str, Any], job: Any) -> dict[str, Any]:
        context_id = self._id_param(params, "contextId", required=False)
        generate = self._insights_generate or tools.structured
        web_provider_fn = self._insights_web_provider or insights_store.configured_web_provider
        embeddings = getattr(self.search_engine, "embeddings", None)
        result = self._run_insight_call(
            insights_plan.refresh_current_context,
            self.sessions,
            context_id=context_id,
            now=self._now(),
            generate=generate,
            embeddings=embeddings,
            title_cache=self._insights_title_cache(),
            search_engine=self.search_engine,
            search_fn=self._insights_search_fn(),
            web_provider_fn=web_provider_fn,
            job=job,
        )
        if result.get("insight"):
            notifications.assistance(self._now(), result["insight"])
            self.output.event("insights.updated", {"action": "refresh", "id": result["insight"]["id"]})
        return result

    def approve_web_insight(self, params: dict[str, Any], job: Any) -> dict[str, Any]:
        insight_id = self._id_param(params, "id")
        generate = self._insights_generate or tools.structured
        web_fn = self._insights_web or tools.web_search
        result = self._run_insight_call(
            insights_plan.approve_web_insight,
            self.sessions,
            insight_id,
            now=self._now(),
            web_fn=web_fn,
            generate=generate,
            job=job,
        )
        notifications.assistance(self._now(), result["insight"])
        self.output.event("insights.updated", {"action": "approve_web", "id": result["insight"]["id"]})
        return result

    def queue_insights_auto(self) -> Any:
        if not self.recording or self._closed:
            return None
        if not insights_store.get_settings(self.sessions)["auto"]:
            return None
        generate = self._insights_generate or tools.structured
        web_provider_fn = self._insights_web_provider or insights_store.configured_web_provider
        embeddings = getattr(self.search_engine, "embeddings", None)

        def work(job: Any) -> dict[str, Any]:
            result = insights_plan.run_auto_triggers(
                self.sessions,
                now=self._now(),
                generate=generate,
                allow_optional=self._insights_allow_optional,
                embeddings=embeddings,
                title_cache=self._insights_title_cache(),
                search_engine=self.search_engine,
                search_fn=self._insights_search_fn(),
                web_provider_fn=web_provider_fn,
                job=job,
            )
            for item in result.get("insights", []):
                notifications.assistance(self._now(), item)
                self.output.event("insights.updated", {"action": "auto", "id": item["id"]})
            return result

        return self.jobs.submit("insights-auto", ASSIST, work)


    # --- reminders and suggestions (backend/server/reminders.py) ---

    def _run_reminder_call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except reminder_store.ReminderValidationError as error:
            raise RequestError("invalid_params", str(error)) from error

    def list_reminders(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._run_reminder_call(reminder_store.list_reminders, self.sessions, params)

    def overdue_reminders(self, params: dict[str, Any]) -> dict[str, Any]:
        return reminder_store.overdue_reminders(self.sessions, now=self._now())

    def create_reminder(self, params: dict[str, Any]) -> dict[str, Any]:
        result = self._run_reminder_call(reminder_store.create_reminder, self.sessions, params, now=self._now())
        self.output.event("reminders.updated", {"action": "create", "id": result["reminder"]["id"]})
        return result

    def update_reminder(self, params: dict[str, Any]) -> dict[str, Any]:
        result = self._run_reminder_call(reminder_store.update_reminder, self.sessions, params, now=self._now())
        self.output.event("reminders.updated", {"action": "update", "id": result["reminder"]["id"]})
        return result

    def complete_reminder(self, params: dict[str, Any]) -> dict[str, Any]:
        result = self._run_reminder_call(reminder_store.complete_reminder, self.sessions, params, now=self._now())
        self.output.event("reminders.updated", {"action": "complete", "id": result["reminder"]["id"]})
        return result

    def delete_reminder(self, params: dict[str, Any]) -> dict[str, Any]:
        result = self._run_reminder_call(reminder_store.delete_reminder, self.sessions, params)
        self.output.event("reminders.updated", {"action": "delete", "id": result["id"]})
        return result

    def import_reminders(self, params: dict[str, Any]) -> dict[str, Any]:
        result = self._run_reminder_call(reminder_store.import_reminders, self.sessions, params, now=self._now())
        if result["imported"] > 0:
            self.output.event("reminders.updated", {"action": "import", "imported": result["imported"]})
        return result

    def list_reminder_suggestions(self, params: dict[str, Any]) -> dict[str, Any]:
        return reminder_store.list_suggestions(self.sessions)

    def accept_reminder_suggestion(self, params: dict[str, Any]) -> dict[str, Any]:
        result = self._run_reminder_call(reminder_store.accept_suggestion, self.sessions, params, now=self._now())
        self.output.event("reminders.updated", {"action": "accept", "id": result["reminder"]["id"]})
        return result

    def dismiss_reminder_suggestion(self, params: dict[str, Any]) -> dict[str, Any]:
        result = self._run_reminder_call(reminder_store.dismiss_suggestion, self.sessions, params, now=self._now())
        self.output.event("reminders.updated", {"action": "dismiss", "id": result["suggestion"]["id"]})
        return result

    def get_reminder_settings(self, params: dict[str, Any]) -> dict[str, Any]:
        return reminder_store.get_settings(self.sessions)

    def set_reminder_settings(self, params: dict[str, Any]) -> dict[str, Any]:
        result = self._run_reminder_call(reminder_store.set_settings, self.sessions, params)
        self.output.event("reminders.updated", {"action": "settings"})
        if self.recording:
            if params.get("fromVideos") is True:
                try:
                    self.run_video_suggestions()
                except Exception:
                    traceback.print_exc(file=sys.stderr)
            if params.get("fromEmail") is True:
                try:
                    for capture_id in reminder_store.unprocessed_email_capture_ids(self.sessions, now=self._now()):
                        self.queue_email_capture(capture_id)
                except Exception:
                    traceback.print_exc(file=sys.stderr)
        return result

    def check_due_reminders(self, *, missed: bool = False) -> list[dict[str, Any]]:
        due = reminder_store.check_due_reminders(self.sessions, now=self._now())
        if due:
            self.output.event("reminders.due", {"reminders": due, "missed": missed})
            title = "Core · Reminder due" if len(due) == 1 else f"Core · {len(due)} reminders due"
            notifications.alert(self._now(), title, " · ".join(r["title"] for r in due[:3]))
        return due

    def run_video_suggestions(self) -> int:
        created = reminder_store.generate_video_suggestions(self.sessions, now=self._now())
        if created > 0:
            self.output.event("reminders.updated", {"action": "video_suggestions", "created": created})
        return created

    def process_capture_reminders(self, capture_id: str) -> None:
        if not self.recording or self._closed:
            return
        cal = reminder_store.process_calendar_capture(self.sessions, capture_id, now=self._now())
        if cal["created"] > 0:
            self.output.event("reminders.updated", {
                "action": "calendar_suggestions", "created": cal["created"],
            })
        course = reminder_store.process_course_capture(self.sessions, capture_id, now=self._now())
        if course["created"] > 0 or course["dismissed"] > 0:
            self.output.event("reminders.updated", {
                "action": "course_suggestions", "created": course["created"], "dismissed": course["dismissed"],
            })
        self.queue_email_capture(capture_id)

    def queue_email_capture(self, capture_id: str) -> Any:
        if not self.recording or self._closed:
            return None
        if not reminder_store.is_email_capture(self.sessions, capture_id):
            return None
        generate = self._email_generate or tools.structured

        def work(job: Any, cid: str = capture_id) -> dict[str, Any]:
            result = reminder_store.extract_email_suggestions(
                job, self.sessions, cid, generate=generate, now=self._now(),
            )
            if result.get("created", 0) > 0:
                self.output.event("reminders.updated", {
                    "action": "email_suggestions", "created": result["created"],
                })
            return result

        return self.jobs.submit(f"reminder-email-{capture_id}", LINK, work)


    def recent_activity(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        return recent_spans(self.sessions, count_param(params, "limit", 20, MAX_LIMIT))


    def media_now(self, params: dict[str, Any]) -> dict[str, Any]:
        """What plays right now (one entry per player). A track that was already playing
        when the backend started is only known after the player's next announcement."""
        if self.media is None or not self.media.available:
            raise RequestError("unavailable", "media tracking is off (--no-tracking, --no-media) or not available here")
        return {"playing": self.media.now(), "media": self.media.status()}


    def recent_media(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        return recent_media_spans(self.sessions, count_param(params, "limit", 20, MAX_LIMIT))


    def recent_browser(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        # Pages and items captured by the browser extension, newest first. Times keep the
        # extension's format (UTC with milliseconds and "Z").
        limit: int = count_param(params, "limit", 20, MAX_LIMIT)
        with self.sessions() as database:
            rows = database.scalars(select(BrowserResource).order_by(
                BrowserResource.updated_at.desc(), BrowserResource.id.desc()).limit(limit))
            rows = list(rows)
            from backend.context.items import Rows, build_items
            from backend.context.keywords import enrich
            from backend.database.main import BrowserCaptureRecord
            latest = {}
            for row in rows:
                capture = database.scalar(select(BrowserCaptureRecord).where(
                    BrowserCaptureRecord.resource_id == row.id).order_by(BrowserCaptureRecord.occurred_at.desc()).limit(1))
                if capture:
                    records = Rows(captures=[dict(id=capture.id, occurred_at=capture.occurred_at,
                        adapter=row.adapter, type=row.type, title=row.title, data=capture.data)])
                    built = build_items(records)
                    enrich(database, built.items, records, persist=False)
                    latest[row.id] = next((item.text.split("\nKeywords: ", 1)[1]
                        for item in built.items if "\nKeywords: " in item.text), "")
            return [{
                "keywords": latest.get(row.id, ""),
                "resourceId": row.id, "schemaVersion": row.schema_version, "id": row.event_id,
                "itemId": row.item_id, "mainType": row.main_type, "adapter": row.adapter, "type": row.type,
                "occurredAt": row.occurred_at.replace(tzinfo=timezone.utc)
                    .isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                "url": row.url, "title": row.title, "data": row.data,
            } for row in rows]


    def recent_files(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        return recent_file_events(self.sessions, count_param(params, "limit", 20, MAX_LIMIT))


    def list_files(self, params: dict[str, Any]) -> dict[str, Any]:
        """Files the watcher knows, by path, with their index status and chunk count."""
        limit: int = count_param(params, "limit", 100, MAX_FILES)
        offset: int = count_param(params, "offset", 0, 10**9, minimum=0)
        status: Any = params.get("status")
        if status is not None and not isinstance(status, str):
            raise RequestError("invalid_params", "status must be a string, e.g. \"indexed\"")

        # "pending" covers the file being processed right now as well.
        statuses: tuple[str, ...] = ("pending", "processing") if status == "pending" else (status,)
        query = select(File) if status is None else select(File).where(File.index_status.in_(statuses))
        with self.sessions() as database:
            total: int = database.scalar(select(func.count()).select_from(query.subquery())) or 0
            files: list[File] = list(database.scalars(
                query.order_by(File.path.collate("NOCASE"), File.id).limit(limit).offset(offset)
            ))
            chunks: dict[int, int] = {
                file_id: count for file_id, count in database.execute(
                    select(Chunk.file_id, func.count())
                    .where(Chunk.file_id.in_([file.id for file in files])).group_by(Chunk.file_id)
                )
            }
            listed: list[dict[str, Any]] = [indexed_file(file, chunks.get(file.id, 0)) for file in files]
        return {"total": total, "files": listed}


    def _require_watcher(self) -> Watcher:
        if self.watcher is None:
            raise RequestError("unavailable", self.recording_elsewhere
                               or "file watching is off (--no-watch)")
        return self.watcher


    def _resolve_ignore_root(self, params: dict[str, Any]) -> Path:
        watcher: Watcher = self._require_watcher()
        raw_root: Any = params.get("root")
        with watcher._lock:
            roots = list(watcher.roots)
        if raw_root is not None:
            if not isinstance(raw_root, str) or not raw_root.strip():
                raise RequestError("invalid_params", "root must be a watched folder path")
            resolved = Path(raw_root).expanduser().resolve()
            if resolved not in roots:
                raise RequestError("invalid_params", f"Folder is not watched: {resolved}")
            return resolved
        if not roots:
            raise RequestError("invalid_params", "No watched folder configured")
        return roots[0]


    def _watch_list_payload(self, watcher: Watcher) -> dict[str, Any]:
        with watcher._lock:
            roots = list(watcher.roots)
            files = list(watcher.files)
        return {**self._locations_payload(roots, files, watcher.handler.pipeline.ignores), "readOnly": False}


    def _locations_payload(self, roots: list[Path], files: list[Path], ignores: dict[Path, Any]) -> dict[str, Any]:
        from backend.fileTrack.ignore import COREIGNORE_NAME, GITIGNORE_NAME, IgnoreMatcher, parse_coreignore_entries

        with self.sessions() as database:
            tracked_rows = list(database.execute(select(File.path, File.index_status)))
        status_by_path: dict[str, str] = {path: st for path, st in tracked_rows}

        root_entries: list[dict[str, Any]] = []
        for root in roots:
            prefix = str(root) + os.sep
            indexed_count = sum(1 for path, st in tracked_rows if path.startswith(prefix) and st == "indexed")
            exists = root.is_dir()
            coreignore = root / COREIGNORE_NAME
            has_coreignore = coreignore.is_file() and not coreignore.is_symlink()
            rule_count = (
                len(parse_coreignore_entries(coreignore.read_text(encoding="utf-8", errors="replace")))
                if has_coreignore else 0
            )
            gitignore = root / GITIGNORE_NAME
            has_local_gitignore = gitignore.is_file() and not gitignore.is_symlink()
            matcher = ignores.get(root) or IgnoreMatcher(root)
            inherited = matcher.inherited_gitignore()
            root_entries.append({
                "path": str(root),
                "name": root.name or str(root),
                "kind": "dir",
                "exists": exists,
                "indexedCount": indexed_count,
                "hasGitignore": has_local_gitignore or inherited is not None,
                "gitignoreInheritedFrom": str(inherited) if (not has_local_gitignore and inherited is not None) else None,
                "hasCoreignore": has_coreignore,
                "coreignoreRuleCount": rule_count,
            })

        file_entries: list[dict[str, Any]] = []
        for file_path in files:
            key = str(file_path)
            file_entries.append({
                "path": key,
                "name": file_path.name,
                "kind": "file",
                "exists": file_path.is_file(),
                "status": status_by_path.get(key),
            })

        return {"roots": root_entries, "files": file_entries}


    def list_watch_paths(self, params: dict[str, Any]) -> dict[str, Any]:
        if self.watcher is None:
            # Another backend records (or watching is off): show what is saved, without changing it.
            from backend.fileTrack.main import WATCH_FOLDER

            roots, files = load_watch_paths(self.sessions, WATCH_FOLDER)
            return {**self._locations_payload(roots, files, {}), "readOnly": True,
                    "reason": self.recording_elsewhere or "file watching is off (--no-watch)"}
        return self._watch_list_payload(self.watcher)


    def add_watch_paths(self, params: dict[str, Any]) -> dict[str, Any]:
        from backend.fileTrack.pipeline import is_valid_document_name
        from backend.parser import SUPPORTED_SUFFIXES

        watcher: Watcher = self._require_watcher()
        raw_paths: Any = params.get("paths")
        if raw_paths is None and "path" in params:
            raw_paths = [params["path"]]
        if not isinstance(raw_paths, list) or not raw_paths or not all(isinstance(p, str) and p.strip() for p in raw_paths):
            raise RequestError("invalid_params", "Provide a non-empty list of file or folder paths")

        with self._ignore_lock:
            with watcher._lock:
                roots = list(watcher.roots)
                files = list(watcher.files)

            added: list[dict[str, str]] = []
            for raw in raw_paths:
                candidate = Path(raw.strip()).expanduser()
                if not candidate.exists():
                    raise RequestError("invalid_params", f"Path does not exist: {raw}")
                resolved = candidate.resolve()
                if resolved.is_dir():
                    problem = watch_root_problem(resolved)
                    if problem:
                        raise RequestError("invalid_params", problem)
                    if resolved not in roots:
                        roots.append(resolved)
                        added.append({"path": str(resolved), "kind": "dir"})
                elif resolved.is_file():
                    if resolved.name.startswith(".") or not is_valid_document_name(resolved):
                        supported = ", ".join(sorted(SUPPORTED_SUFFIXES))
                        raise RequestError("invalid_params", f"Unsupported file {resolved.name}. Supported types: {supported}")
                    if resolved not in files:
                        files.append(resolved)
                        added.append({"path": str(resolved), "kind": "file"})
                else:
                    raise RequestError("invalid_params", f"Path must be a file or folder: {raw}")

            save_watch_paths(self.sessions, roots, files)
            removed, queued = watcher.update_targets(roots, files)
            return {
                **self._watch_list_payload(watcher),
                "added": added,
                "removedFiles": sum(1 for item in removed if item.get("status") == "deleted"),
                "queued": len(queued),
            }


    def remove_watch_path(self, params: dict[str, Any]) -> dict[str, Any]:
        watcher: Watcher = self._require_watcher()
        raw: Any = params.get("path")
        if not isinstance(raw, str) or not raw.strip():
            raise RequestError("invalid_params", "path must be a non-empty string")
        target = Path(raw.strip()).expanduser().resolve()

        with self._ignore_lock:
            with watcher._lock:
                roots = [r for r in watcher.roots if r != target]
                files = [f for f in watcher.files if f != target]
                unchanged = len(roots) == len(watcher.roots) and len(files) == len(watcher.files)
            if unchanged:
                raise RequestError("invalid_params", f"Path is not currently watched: {target}")
            save_watch_paths(self.sessions, roots, files)
            removed, queued = watcher.update_targets(roots, files)
            return {
                **self._watch_list_payload(watcher),
                "removedFiles": sum(1 for item in removed if item.get("status") == "deleted"),
                "queued": len(queued),
            }


    def _write_coreignore(self, folder: Path, content: str) -> tuple[str, bool]:
        from backend.fileTrack.ignore import COREIGNORE_NAME

        folder.mkdir(parents=True, exist_ok=True)
        coreignore: Path = folder / COREIGNORE_NAME
        if coreignore.is_dir() or coreignore.is_symlink():
            raise RequestError("invalid_params", f"{COREIGNORE_NAME} must be a regular file")

        normalized: str = content.replace("\r\n", "\n").replace("\r", "\n")
        if normalized == "":
            if coreignore.is_file():
                coreignore.unlink()
            return "", False
        saved = normalized if normalized.endswith("\n") else normalized + "\n"
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as stream:
            stream.write(saved)
        try:
            os.replace(stream.name, coreignore)
        finally:
            Path(stream.name).unlink(missing_ok=True)
        return saved, coreignore.is_file()


    def _read_coreignore(self, folder: Path) -> tuple[str, bool]:
        from backend.fileTrack.ignore import COREIGNORE_NAME

        coreignore: Path = folder / COREIGNORE_NAME
        if coreignore.is_dir() or coreignore.is_symlink():
            raise RequestError("invalid_params", f"{COREIGNORE_NAME} must be a regular file")
        exists: bool = coreignore.is_file()
        content: str = coreignore.read_text(encoding="utf-8", errors="replace") if exists else ""
        return content, exists


    def _ignore_payload(self, folder: Path, content: str, exists: bool) -> dict[str, Any]:
        from backend.fileTrack.ignore import COREIGNORE_NAME, GITIGNORE_NAME, IgnoreMatcher, parse_coreignore_entries
        from backend.fileTrack.pipeline import EXCLUDED_NAMES

        gitignore: Path = folder / GITIGNORE_NAME
        has_local_gitignore = gitignore.is_file() and not gitignore.is_symlink()
        matcher = (self.watcher.handler.pipeline.ignores.get(folder) if self.watcher else None) or IgnoreMatcher(folder)
        inherited = matcher.inherited_gitignore()
        return {
            "folder": str(folder),
            "path": str(folder / COREIGNORE_NAME),
            "exists": exists,
            "content": content,
            "rules": parse_coreignore_entries(content),
            "gitignore": {
                "path": str(gitignore if has_local_gitignore or inherited is None else inherited),
                "exists": has_local_gitignore or inherited is not None,
                "inheritedFrom": str(inherited) if (not has_local_gitignore and inherited is not None) else None,
            },
            "defaults": sorted(EXCLUDED_NAMES),
        }


    def get_ignore(self, params: dict[str, Any]) -> dict[str, Any]:
        """Read a watched folder's optional `.coreignore` file and default exclusions."""
        folder: Path = self._resolve_ignore_root(params)
        content, exists = self._read_coreignore(folder)
        return self._ignore_payload(folder, content, exists)


    def set_ignore(self, params: dict[str, Any]) -> dict[str, Any]:
        with self._ignore_lock:
            folder: Path = self._resolve_ignore_root(params)
            if "previous" in params and self._read_coreignore(folder)[0] != params["previous"]:
                raise RequestError("invalid_params", "Ignore rules changed on disk. Copy your edits and reload the rules.")
            return self._save_ignore(folder, params)


    def _save_ignore(self, folder: Path, params: dict[str, Any]) -> dict[str, Any]:
        """Save `.coreignore` in the watched folder and reconcile indexed files right away."""
        watcher: Watcher = self._require_watcher()
        content: Any = params.get("content")
        if not isinstance(content, str) or len(content) > MAX_IGNORE_BYTES:
            raise RequestError("invalid_params", f"content must be a string up to {MAX_IGNORE_BYTES} characters")

        saved, exists = self._write_coreignore(folder, content)
        if not watcher.handler.pipeline.is_scoped:
            watcher.handler.pipeline.set_watch_targets(watcher.roots, watcher.files)
        removed, queued = watcher.handler.reconcile(folder, queue_new=True)
        removed_count: int = sum(1 for item in removed if item.get("status") == "deleted")
        return {
            **self._ignore_payload(folder, saved, exists),
            "removed": removed_count,
            "queued": len(queued),
        }


    def add_ignore_path(self, params: dict[str, Any]) -> dict[str, Any]:
        """Exclude a file or folder inside a watched root via `.coreignore` and drop it from the index."""
        from backend.fileTrack.ignore import IgnoreMatcher, is_exact_rule_for, to_ignore_pattern

        watcher: Watcher = self._require_watcher()
        raw_path: Any = params.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise RequestError("invalid_params", "path must be a non-empty string")
        kind: Any = params.get("kind")
        if kind is not None and kind not in ("file", "dir"):
            raise RequestError("invalid_params", "kind must be \"file\" or \"dir\"")

        target = Path(raw_path.strip()).expanduser().resolve()
        with self._ignore_lock:
            root = self._resolve_ignore_root(params) if params.get("root") is not None else watcher.handler.pipeline.root_for(target)
            if root is None or target == root or not target.is_relative_to(root):
                raise RequestError("invalid_params", "Path is not inside any watched folder")
            is_dir = (kind == "dir") if kind is not None else target.is_dir()
            rel = target.relative_to(root).as_posix()

            matcher = watcher.handler.pipeline.ignores.get(root) or IgnoreMatcher(root)
            content, _ = self._read_coreignore(root)
            lines = content.splitlines()
            # Drop an earlier explicit `!/rel` override first so `.gitignore` or wildcards take back over cleanly.
            filtered = [
                line for line in lines
                if not is_exact_rule_for(line, rel, is_dir=is_dir, negated=True, case_sensitive=matcher.case_sensitive)
            ]
            if len(filtered) != len(lines):
                content, _ = self._write_coreignore(root, "\n".join(filtered))
                matcher.clear()

            if not matcher.is_ignored(target, is_dir=is_dir):
                pattern = to_ignore_pattern(rel, is_dir=is_dir)
                if not any(
                    is_exact_rule_for(line, rel, is_dir=is_dir, negated=False, case_sensitive=matcher.case_sensitive)
                    for line in filtered
                ):
                    filtered.append(pattern)
                content, _ = self._write_coreignore(root, "\n".join(filtered))
                matcher.clear()

            saved, exists = self._read_coreignore(root)
            removed, queued = watcher.handler.reconcile(root, queue_new=True)
            removed_count = sum(1 for item in removed if item.get("status") == "deleted")
            return {
                "path": str(target),
                "root": str(root),
                "removed": removed_count,
                "queued": len(queued),
                "ignore": self._ignore_payload(root, saved, exists),
            }


    def unignore_path(self, params: dict[str, Any]) -> dict[str, Any]:
        """Re-include an ignored file or folder and queue it for indexing."""
        from backend.fileTrack.ignore import IgnoreMatcher, is_exact_rule_for, to_ignore_pattern

        watcher: Watcher = self._require_watcher()
        raw_path: Any = params.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise RequestError("invalid_params", "path must be a non-empty string")
        kind: Any = params.get("kind")
        if kind is not None and kind not in ("file", "dir"):
            raise RequestError("invalid_params", "kind must be \"file\" or \"dir\"")

        target = Path(raw_path.strip()).expanduser().resolve()
        with self._ignore_lock:
            root = self._resolve_ignore_root(params) if params.get("root") is not None else watcher.handler.pipeline.root_for(target)
            if root is None or target == root or not target.is_relative_to(root):
                raise RequestError("invalid_params", "Path is not inside any watched folder")
            is_dir = (kind == "dir") if kind is not None else target.is_dir()

            matcher = watcher.handler.pipeline.ignores.get(root) or IgnoreMatcher(root)
            matcher.clear()
            action = "already_tracked"

            for _ in range(4):
                match = matcher.explain_ignored(target, is_dir=is_dir)
                if match is None:
                    break
                effective = match.matched_path
                effective_is_dir = match.is_dir_match
                if match.source_kind == "coreignore" and match.source_file.parent.is_relative_to(root):
                    rel_to_source = effective.relative_to(match.source_file.parent).as_posix()
                    if is_exact_rule_for(
                        match.pattern, rel_to_source, is_dir=effective_is_dir,
                        negated=False, case_sensitive=matcher.case_sensitive,
                    ):
                        existing_text, _ = self._read_coreignore(match.source_file.parent)
                        lines = existing_text.splitlines()
                        if 1 <= match.line_number <= len(lines):
                            del lines[match.line_number - 1]
                            self._write_coreignore(match.source_file.parent, "\n".join(lines))
                            matcher.clear()
                            action = "removed_rule"
                            continue

                dest_dir = match.source_file.parent if match.source_file.parent.is_relative_to(root) else root
                rel_to_dest = effective.relative_to(dest_dir).as_posix()
                negation = "!" + to_ignore_pattern(rel_to_dest, is_dir=effective_is_dir)
                existing_text, _ = self._read_coreignore(dest_dir)
                lines = existing_text.splitlines()
                if negation not in lines:
                    lines.append(negation)
                    self._write_coreignore(dest_dir, "\n".join(lines))
                    matcher.clear()
                    action = "added_negation"
                else:
                    break

            saved, exists = self._read_coreignore(root)
            removed, queued = watcher.handler.reconcile(root, queue_new=True)
            removed_count = sum(1 for item in removed if item.get("status") == "deleted")
            return {
                "path": str(target),
                "root": str(root),
                "action": action,
                "removed": removed_count,
                "queued": len(queued),
                "ignore": self._ignore_payload(root, saved, exists),
            }


    def list_ignored_files(self, params: dict[str, Any]) -> dict[str, Any]:
        """List supported files and folders currently excluded by `.coreignore` or `.gitignore`."""
        watcher: Watcher = self._require_watcher()
        limit: int = count_param(params, "limit", 500, MAX_FILES)
        raw_root: Any = params.get("root")
        root: Path | None = self._resolve_ignore_root(params) if raw_root is not None else None
        watcher.handler.pipeline.clear_ignore_caches()
        items, truncated = watcher.handler.pipeline.iter_ignored_entries(root, limit=limit)
        return {"items": items, "total": len(items), "truncated": truncated}


    def pause_tracking(self, params: dict[str, Any]) -> dict[str, Any]:
        # One switch for privacy: windows and media alike.
        for part in self.trackers():
            part.pause()
        return {key: value for key, value in self.components().items() if key in ("tracking", "media")}


    def resume_tracking(self, params: dict[str, Any]) -> dict[str, Any]:
        for part in self.trackers():
            part.resume()
        return {key: value for key, value in self.components().items() if key in ("tracking", "media")}


    def trackers(self) -> list[Any]:
        parts: list[Any] = [part for part in (self.tracking, self.media) if part is not None and part.available]
        if not parts:
            raise RequestError("unavailable", self.recording_elsewhere
                               or "activity tracking is off (--no-tracking) or not available here")
        return parts


    # --- events from the watcher and the tracker (their threads) ---

    def on_browser_capture(self, result: dict[str, Any]) -> None:
        # A page or video the extension sent (the receiver's thread): the app refreshes its lists.
        if self.contexts:
            self.contexts.trigger()
        self.output.event("browser.capture", {key: result.get(key) for key in ("resourceId", "updated")})
        capture_id = result.get("id")
        if self.recording and not result.get("duplicate") and isinstance(capture_id, str) and capture_id:
            try:
                self.process_capture_reminders(capture_id)
            except Exception:
                traceback.print_exc(file=sys.stderr)


    def on_file_result(self, info: dict[str, Any]) -> None:
        try:
            if info.get("status") == "queued":
                # Files waiting to be indexed (one event per batch, not per file).
                self.output.event("file.queued", {"count": info.get("count", 0)})
                return
            if info.get("status") == "indexed":
                self._links_pending.set()
            event: dict[str, Any] | None = record_file_event(self.sessions, info)
            if event is not None:
                if self.contexts:
                    self.contexts.trigger()
                self.output.event("file.event", {**event, "name": info.get("name"), "chunks": info.get("chunks")})
        except Exception:
            # Never break the watcher's batch over one result.
            traceback.print_exc(file=sys.stderr)


    def on_span(self, span: FocusSpan) -> None:
        try:
            self.output.event("activity.span", record_span(self.sessions, span))
            if self.contexts:
                self.contexts.trigger()
        except Exception:
            traceback.print_exc(file=sys.stderr)


    def on_media_playing(self, playing: dict[str, Any]) -> None:
        # Live only: what is stored is the media span when the track ends.
        self.output.event("media.playing", playing)


    def on_media_span(self, span: MediaSpan) -> None:
        try:
            self.output.event("media.span", record_media_span(self.sessions, span))
        except Exception:
            traceback.print_exc(file=sys.stderr)


def protocol_stream() -> TextIO:
    """Keep stdout for protocol messages only and send everything else to stderr.

    File descriptor 1 is pointed at stderr, so a stray print from Python or from a native
    library cannot break a line; protocol messages go to a private copy of the real stdout.
    """
    sys.stdout.flush()
    stream: TextIO = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    return stream


def main() -> None:
    from backend.embedding.main import INDEX_DIR
    from backend.fileTrack.main import WATCH_FOLDER

    parser = argparse.ArgumentParser(description="Python backend for the desktop app: JSON lines on stdin/stdout.")
    parser.add_argument("--database", type=Path, default=DATABASE_PATH)
    parser.add_argument("--index-dir", type=Path, default=INDEX_DIR)
    parser.add_argument("--watch", type=Path, default=None, help="override watched folder (otherwise saved watch paths or default)")
    parser.add_argument("--no-watch", action="store_true", help="do not start the file watcher")
    parser.add_argument("--no-tracking", action="store_true", help="do not start activity tracking (windows and media)")
    parser.add_argument("--no-media", action="store_true", help="track windows but not what Spotify or Music plays")
    parser.add_argument("--no-browser", action="store_true",
                        help="do not receive the browser extension's captures (127.0.0.1:8000)")
    parser.add_argument("--browser-port", type=int, default=None,
                        help="port of the browser receiver (default SECOND_BRAIN_PORT or 8000)")
    args = parser.parse_args()

    output: Output = Output(protocol_stream())
    sys.stdin.reconfigure(encoding="utf-8")

    def terminate(signum: int, frame: Any) -> None:
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, terminate)

    try:
        from backend.embedding.main import EmbeddingStore, load_model
        from backend.embedding.search import SearchEngine
        from backend.fileTrack.pipeline import FilePipeline

        engine = create_engine(f"sqlite:///{args.database}")
        initialize_database(engine)
        sessions: sessionmaker[Session] = sessionmaker(bind=engine)
        # One model in memory; search and the watcher keep separate index snapshots.
        model: Any = load_model()
        server: Server = Server(output, sessions, SearchEngine(EmbeddingStore(args.index_dir, model), sessions))
        # `lock` stays open while this process serves; closing it would let a second backend record.
        records: bool = not (args.no_watch and args.no_tracking and args.no_browser)
        lock, elsewhere = recorder_lock(args.database) if records else (None, None)
        if elsewhere:  # search, answers and the recorded history still work; only recording is off
            log(f"not recording: {elsewhere}")
            server.recording_elsewhere = elsewhere
            args.no_watch = args.no_tracking = args.no_browser = True
        if not args.no_browser:
            from backend.server.http import PORT

            server.receiver = Receiver(args.browser_port or PORT, sessions, server.on_browser_capture)
        if not args.no_watch:
            if args.watch is not None:
                watch_folder: Path = args.watch.resolve()
                watch_folder.mkdir(parents=True, exist_ok=True)
                watch_roots, watch_files = [watch_folder], []
            else:
                watch_roots, watch_files = load_watch_paths(sessions, WATCH_FOLDER)
            pipeline: FilePipeline = FilePipeline(
                EmbeddingStore(args.index_dir, model), sessions,
                watch_roots=watch_roots, watched_files=watch_files,
            )
            server.link_search = SearchEngine(EmbeddingStore(args.index_dir, model), sessions)
            server.watcher = Watcher(watch_roots, pipeline, server.on_file_result, files=watch_files)
        if not args.no_tracking:
            server.tracking = Tracking(server.on_span)
            if not args.no_media:
                server.media = Media(server.on_media_span, server.on_media_playing)
        if lock is not None or (records and not elsewhere):  # the recording backend builds segments
            from backend.embedding.main import MODEL_NAME

            server.recording = True
            server.contexts = ContextJob(sessions, model.encode, MODEL_NAME,
                                         ongoing=server.tracking.ongoing if server.tracking is not None else None,
                                         on_update=server.on_contexts_updated)
    except Exception as error:
        traceback.print_exc(file=sys.stderr)
        output.event("fatal", {"message": f"{type(error).__name__}: {error}"})
        raise SystemExit(1)

    server.serve(sys.stdin)
    from backend.AI import llm

    llm.unload()
    log("stopped")


if __name__ == "__main__":
    main()
