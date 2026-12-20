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
import traceback
from collections.abc import Callable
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
from backend.server.jobs import Queue, Schedule, USER, LINK
from backend.database.main import Link, LinkRequest, RuntimeState, Recap
from backend.AI import background, tools
from backend.database.main import DATABASE_PATH, BrowserResource, Chunk, File, initialize_database
from backend.server.history import (
    local_time, record_file_event, record_media_span, record_span, recent_file_events, recent_media_spans, recent_spans,
)

PROTOCOL_VERSION: int = 1
WORKERS: int = 2
MAX_PENDING: int = 16  # requests waiting or running; more are answered with "busy"
MAX_RESULTS: int = 50
MAX_LIMIT: int = 500
MAX_FILES: int = 1000  # per files.list page
MAX_IGNORE_BYTES: int = 100_000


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
        "project_id": file.project_id, "chunks": chunks, "error": file.last_error,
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


class Watcher:
    """The file watcher (backend/fileTrack) in this process instead of its own command."""

    def __init__(self, folder: Path, pipeline: Any, on_result: Callable[[dict[str, Any]], None]) -> None:
        from backend.fileTrack.customHandler import customHandler

        self.folder: Path = folder
        self.handler: Any = customHandler(buffer_seconds=2, pipeline=pipeline, on_result=on_result)
        self.state: str = "starting"
        self.error: str | None = None
        self._observer: Any = None
        self._thread: Thread = Thread(target=self._start, name="watcher-start", daemon=True)


    def start(self) -> None:
        # The first scan reads the index and queues every file; requests are served meanwhile.
        self._thread.start()


    def _start(self) -> None:
        from backend.fileTrack.main import start_watching

        try:
            self._observer = start_watching(self.folder, self.handler)
            self.state = "running"
        except Exception as error:
            self.state, self.error = "failed", f"{type(error).__name__}: {error}"
            log(f"watcher failed: {self.error}")


    def stop(self) -> None:
        if self._thread.ident is not None:  # started
            self._thread.join()
        if self._observer is not None:
            self._observer.stop()
            self._observer.join()
        self.handler.close()
        self.state = "stopped"


    def status(self) -> dict[str, Any]:
        return {"state": self.state, "folder": str(self.folder), **({"error": self.error} if self.error else {})}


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

        self.handlers: dict[str, Callable[[dict[str, Any]], Any]] = {
            "status": self.status,
            "search": self.search,
            "ask": self.ask,
            "tools.run": self.tool_request,
            "settings.get": self.get_settings,
            "settings.update": self.update_settings,
            "models.list": self.list_models,
            "models.select": self.select_model,
            "jobs.status": lambda _: self.jobs.status(),
            "jobs.cancel": lambda p: {"cancelled": self.jobs.cancel(p.get("id"))},
            "links.list": self.links,
            "links.decide": self.decide_link,
            "links.passages": self.link_passages,
            "assistance.get": self.assistance,
            "assistance.save": self.save_recap,
            "assistance.set": self.set_assistance,
            "activity.recent": self.recent_activity,
            "media.recent": self.recent_media,
            "media.now": self.media_now,
            "browser.recent": self.recent_browser,
            **{f"notes.{operation}": lambda params, op=operation: self.notes(op, params)
               for operation in ("list", "count", "save", "delete")},
            "files.list": self.list_files,
            "files.recent": self.recent_files,
            "files.ignore.get": self.get_ignore,
            "files.ignore.set": self.set_ignore,
            "tracking.pause": self.pause_tracking,
            "tracking.resume": self.resume_tracking,
            "contexts.list": self.list_contexts,
            "contexts.segments": self.context_segments,
            "contexts.rename": self.rename_context,
            "contexts.confirm": self.confirm_context,
            "contexts.merge": self.merge_contexts,
            "contexts.refresh": self.refresh_contexts,
            "segments.move": self.move_segment,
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
                                      lambda job: background.assist(job, self.sessions))
            self._links_pending.set()
            self._automatic = Thread(target=self._tick, daemon=True, name="opportunities")
            self._automatic.start()
        self.output.event("ready", {"protocol": PROTOCOL_VERSION, "pid": os.getpid(), **self.components()})


    def _tick(self):
        while not self._stop_automatic.wait(1):
            try:
                self._schedule.tick()
                if (self.link_search and self.watcher and self.watcher.state == "running"
                        and self._links_pending.is_set()):
                    self._links_pending.clear()
                    self._enqueue_links()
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
            else:
                # A newer version arrived during an older job. Retry once it releases the key.
                queued.future.add_done_callback(lambda _: self._links_pending.set())

    def links(self, params):
        source, target = aliased(File), aliased(File)
        current = ((source.hash == Link.source_hash) & (target.hash == Link.target_hash)
                   & (source.index_status == "indexed") & (target.index_status == "indexed"))
        query = (select(Link, source.path, target.path, current.label("current"))
                 .join(source, source.id == Link.source_id).join(target, target.id == Link.target_id)
                 .where((Link.decision != "suggested") | current)
                 .order_by((Link.decision == "suggested").desc(), Link.source_id, Link.target_id).limit(200))
        with self.sessions() as db:
            return {"links": [dict(source=row.source_id, target=row.target_id, decision=row.decision,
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

    def decide_link(self, params):
        choice = params.get("decision")
        if choice not in ("accepted", "rejected"):
            raise RequestError("invalid_params", "Choose accepted or rejected")
        with self.sessions.begin() as db:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            edge = self._requested_link(db, params)
            if edge.decision == "suggested":
                for key, version in ((edge.source_id, edge.source_hash), (edge.target_id, edge.target_hash)):
                    file = db.get(File, key)
                    if not file or file.index_status != "indexed" or file.hash != version:
                        raise RequestError("invalid_params", "File changed. Refresh the file list.")
            edge.decision = choice
        return {"decision": choice}

    def get_settings(self, params):
        from backend.server import settings
        return dict(settings=settings.preferences(), initialized="preferences" in settings.read())

    def update_settings(self, params):
        from backend.server import settings
        try:
            return dict(settings=settings.update(params))
        except (ValueError, OSError) as exc:
            raise RequestError("invalid_params", str(exc)) from exc

    def list_models(self, params):
        from backend.AI import provider, ollama
        try:
            models = ollama.get_models()
            error = None
        except (RuntimeError, ValueError) as exc:
            models, error = [], str(exc)
        return dict(selection=provider.get(), models=models, ollamaError=error)

    def select_model(self, params):
        from backend.AI import provider, ollama
        choice, name = params.get("provider"), params.get("model", "")
        if choice == "builtin":
            value = dict(provider=choice, model="")
        elif choice == "ollama" and isinstance(name, str) and any(
                m["name"] == name and m["usable"] for m in ollama.get_models()):
            value = dict(provider=choice, model=name)
        else:
            raise RequestError("invalid_params", "Select an installed local text-generation model")
        provider.save(value)
        return value

    def notes(self, operation, params):
        from backend.server.notes import handle
        try:
            from backend.database.main import RuntimeState
            # Pin the existing location rather than moving user files.
            with self.sessions.begin() as db:
                setting = db.get(RuntimeState, "notes:directory")
                if setting is None:
                    folder = getattr(self.watcher, "folder", None) or WATCH_FOLDER
                    setting = RuntimeState(key="notes:directory", value=str(Path(folder).expanduser().resolve()))
                    db.add(setting)
                folder = Path(setting.value)
            return handle(folder, self.sessions, operation, params)
        except (OSError, ValueError) as exc:
            raise RequestError("invalid_params", str(exc)) from exc

    def save_recap(self, params):
        """Only an explicit desktop request may publish a draft into the watched root."""
        root = self._require_watcher().folder.resolve()
        with self.sessions() as db:
            draft = db.get(Recap, self._id_param(params, "id"))
            if draft is None:
                raise RequestError("invalid_params", "Unknown recap")
            name = f"recap-{draft.id}-{draft.fingerprint[:12]}.md"
            if Path(name).name != name:
                raise RequestError("invalid_params", "Invalid recap identifier")
            lines = ["# Core recap", "", "AI-generated draft · " + local_time(draft.created_at),
                     "", draft.text, "", "## Source activities", ""]
            for source in draft.sources:
                refs = ", ".join(f"{table} #{key}" for table, key in source["refs"])
                lines.append(f"- {source['text']} ({refs})")
        folder = root / "generated"
        if folder.is_symlink():
            raise RequestError("invalid_params", "The generated directory cannot be a symbolic link")
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        data = ("\n".join(lines) + "\n").encode()
        # Publish a complete file atomically. A user's edits always take precedence.
        with tempfile.NamedTemporaryFile(dir=folder) as temp:
            temp.write(data)
            temp.flush()
            try:
                os.link(temp.name, path)
            except FileExistsError:
                if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
                    raise RequestError("invalid_params", "A different file already exists. Your edits were preserved.")
        return {"path": str(path)}

    def assistance(self, params):
        with self.sessions() as db:
            return dict(enabled=background.enabled(db), drafts=[
                dict(id=r.id, createdAt=local_time(r.created_at), text=r.text, sources=r.sources)
                for r in db.scalars(select(Recap).order_by(Recap.id.desc()).limit(10))])

    def set_assistance(self, params):
        if type(params.get("enabled")) is not bool:
            raise RequestError("invalid_params", "Provide enabled as a boolean")
        with self.sessions.begin() as db:
            db.merge(RuntimeState(key="recaps", value=params["enabled"]))
        return self.assistance({})

    def tool_request(self, params, job):
        question = params.get("query")
        approved = params.get("approvedWebQuery")
        if (not isinstance(question, str) or not question.strip() or len(question) > 1200
                or approved is not None and (not isinstance(approved, str) or len(approved) > 300)):
            raise RequestError("invalid_params", "Supply a question and optional exact approved web query")
        def retrieve(query, count):
            with self._search_lock:
                return self.search_engine.search(query, count, "chunks")
        return tools.run(job, question, retrieve, self.status, self.recent_files, approved)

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
        if method in ("ask", "tools.run", "contexts.refresh"):
            key = "review" if method == "contexts.refresh" else f"{method}-{request_id}"
            def work(job):
                return handler(params, job)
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
        # An answer from the indexed files by the local LLM, with its numbered sources (RAG).
        # files_only=false lets the model answer from general knowledge when the files do not.
        # history (earlier {question, answer} pairs) lets a follow-up refer back to them.
        # general=true skips the files: the model's own answer, shown next to one from the files.
        # The first question loads the model (a few seconds); an answer takes several more.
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
        general: Any = params.get("general", False)
        if not isinstance(general, bool):
            raise RequestError("invalid_params", "general must be true or false")
        turns: list[dict[str, str]] = [{"question": turn["question"], "answer": turn["answer"]} for turn in history]
        from backend.AI import llm, rag

        def generate(messages: list[dict[str, str]]) -> str:
            if job:
                job.check("Generating answer")
            return llm.generate_response(messages, max_tokens=rag.MAX_ANSWER_TOKENS)

        def generate_from_files(messages: list[dict[str, str]]) -> str:
            if job:
                job.check("Generating answer")
            return llm.generate_response(messages, max_tokens=rag.MAX_ANSWER_TOKENS,
                                         temperature=rag.ANSWER_TEMPERATURE)

        if general:  # only the model's own knowledge, no search
            try:
                return rag.general_answer(query, generate, turns)
            except FileNotFoundError as error:
                raise RequestError("unavailable", str(error)) from error
        if self.search_engine is None:
            raise RequestError("unavailable", "search is not available")

        def search(question: str, count: int) -> list[Any]:
            with self._search_lock:
                return self.search_engine.search(question, count, "chunks")

        try:
            return rag.answer(query, search, generate_from_files, k, files_only, self._embedder(), turns)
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
        return {**result, "job": self.components()["contexts"]}


    def context_segments(self, params: dict[str, Any]) -> dict[str, Any]:
        unassigned: Any = params.get("unassigned", False)
        if not isinstance(unassigned, bool):
            raise RequestError("invalid_params", "unassigned must be true or false")
        context_id: int | None = None if unassigned else self._id_param(params, "contextId")
        limit: int = count_param(params, "limit", 50, MAX_LIMIT)
        try:
            return {"segments": context_queries.list_segments(self.sessions, context_id, limit)}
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
            from backend.database.main import Evidence, Description, BrowserCaptureRecord
            keywords = {}
            for resource_id, capture_id in database.execute(select(
                    BrowserCaptureRecord.resource_id, BrowserCaptureRecord.id).where(
                        BrowserCaptureRecord.resource_id.in_([row.id for row in rows])).order_by(BrowserCaptureRecord.occurred_at)):
                keywords.setdefault(resource_id, {})[capture_id] = None
            descriptions = {}
            for refs, text in database.execute(select(Evidence.refs, Description.text).join(
                    Description, Evidence.description == Description.key).where(Evidence.segment_id.in_(
                        select(BrowserCaptureRecord.segment_id).where(BrowserCaptureRecord.resource_id.in_([row.id for row in rows]))))):
                if "\nKeywords: " in text:
                    for table, key in refs:
                        if table == "browser_captures":
                            descriptions[key] = text.split("\nKeywords: ", 1)[1]
            latest = {resource: next((descriptions[key] for key in reversed(captures) if key in descriptions), "")
                      for resource, captures in keywords.items()}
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

        query = select(File) if status is None else select(File).where(File.index_status == status)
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


    def _ignore_payload(self, folder: Path, content: str, exists: bool) -> dict[str, Any]:
        from backend.fileTrack.ignore import COREIGNORE_NAME, GITIGNORE_NAME
        from backend.fileTrack.pipeline import EXCLUDED_NAMES

        gitignore: Path = folder / GITIGNORE_NAME
        return {
            "folder": str(folder),
            "path": str(folder / COREIGNORE_NAME),
            "exists": exists,
            "content": content,
            "gitignore": {"path": str(gitignore), "exists": gitignore.is_file() and not gitignore.is_symlink()},
            "defaults": sorted(EXCLUDED_NAMES),
        }


    def get_ignore(self, params: dict[str, Any]) -> dict[str, Any]:
        """Read the watched folder's optional `.coreignore` file and default exclusions."""
        from backend.fileTrack.ignore import COREIGNORE_NAME

        folder: Path = self._require_watcher().folder
        coreignore: Path = folder / COREIGNORE_NAME
        if coreignore.is_dir() or coreignore.is_symlink():
            raise RequestError("invalid_params", f"{COREIGNORE_NAME} must be a regular file")
        exists: bool = coreignore.is_file()
        content: str = coreignore.read_text(encoding="utf-8", errors="replace") if exists else ""
        return self._ignore_payload(folder, content, exists)


    def set_ignore(self, params: dict[str, Any]) -> dict[str, Any]:
        with self._ignore_lock:
            if "previous" in params and self.get_ignore({})["content"] != params["previous"]:
                raise RequestError("invalid_params", "Ignore rules changed on disk. Copy your edits and reload the rules.")
            return self._save_ignore(params)

    def _save_ignore(self, params: dict[str, Any]) -> dict[str, Any]:
        """Save `.coreignore` in the watched folder and reconcile indexed files right away."""
        from backend.fileTrack.ignore import COREIGNORE_NAME

        watcher: Watcher = self._require_watcher()
        content: Any = params.get("content")
        if not isinstance(content, str) or len(content) > MAX_IGNORE_BYTES:
            raise RequestError("invalid_params", f"content must be a string up to {MAX_IGNORE_BYTES} characters")

        folder: Path = watcher.folder
        folder.mkdir(parents=True, exist_ok=True)
        coreignore: Path = folder / COREIGNORE_NAME
        if coreignore.is_dir() or coreignore.is_symlink():
            raise RequestError("invalid_params", f"{COREIGNORE_NAME} must be a regular file")

        normalized: str = content.replace("\r\n", "\n").replace("\r", "\n")
        if normalized == "":
            if coreignore.is_file():
                coreignore.unlink()
            saved: str = ""
        else:
            saved = normalized if normalized.endswith("\n") else normalized + "\n"
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as stream:
                stream.write(saved)
            try:
                os.replace(stream.name, coreignore)
            finally:
                Path(stream.name).unlink(missing_ok=True)

        watcher.handler.pipeline.set_watch_root(folder)
        removed, queued = watcher.handler.reconcile(folder, queue_new=True)
        removed_count: int = sum(1 for item in removed if item.get("status") == "deleted")
        return {
            **self._ignore_payload(folder, saved, coreignore.is_file()),
            "removed": removed_count,
            "queued": len(queued),
        }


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


    def on_file_result(self, info: dict[str, Any]) -> None:
        try:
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
    parser.add_argument("--watch", type=Path, default=WATCH_FOLDER, help="folder the file watcher indexes")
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
            watch_folder: Path = args.watch.resolve()
            pipeline: FilePipeline = FilePipeline(
                EmbeddingStore(args.index_dir, model), sessions, watch_root=watch_folder,
            )
            server.link_search = SearchEngine(EmbeddingStore(args.index_dir, model), sessions)
            server.watcher = Watcher(watch_folder, pipeline, server.on_file_result)
        if not args.no_tracking:
            server.tracking = Tracking(server.on_span)
            if not args.no_media:
                server.media = Media(server.on_media_span, server.on_media_playing)
        if lock is not None or (records and not elsewhere):  # the recording backend builds segments
            from backend.embedding.main import MODEL_NAME

            server.contexts = ContextJob(sessions, model.encode, MODEL_NAME,
                                         ongoing=server.tracking.ongoing if server.tracking is not None else None,
                                         on_update=server.on_contexts_updated)
    except Exception as error:
        traceback.print_exc(file=sys.stderr)
        output.event("fatal", {"message": f"{type(error).__name__}: {error}"})
        raise SystemExit(1)

    server.serve(sys.stdin)
    log("stopped")


if __name__ == "__main__":
    main()
