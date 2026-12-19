import argparse
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import sys
from threading import BoundedSemaphore, Lock
import traceback
from typing import Any, Callable, TextIO

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker

from backend.database.main import (
    BrowserCaptureRecord, BrowserResource, Chunk, DATABASE_PATH, DesktopActivity, File, FileEvent,
    initialize_database,
)


class RequestError(Exception):
    def __init__(self, code: str, message: str, request_id: int | str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.request_id = request_id


class Output:
    def __init__(self, stream: TextIO) -> None:
        self.stream = stream
        self._lock = Lock()
        self._broken = False

    def send(self, message: dict[str, Any]) -> None:
        line = json.dumps(message, ensure_ascii=False, allow_nan=False)
        with self._lock:
            if self._broken:
                return
            try:
                self.stream.write(line + "\n")
                self.stream.flush()
            except (OSError, ValueError):
                self._broken = True

    def result(self, request_id: int | str, data: Any) -> None:
        self.send({"id": request_id, "result": data})

    def error(self, request_id: int | str | None, code: str, message: str) -> None:
        self.send({"id": request_id, "error": {"code": code, "message": message}})

    def event(self, name: str, data: dict[str, Any]) -> None:
        self.send({"event": name, "data": data})


def parse_request(line: str) -> tuple[int | str, str, dict[str, Any]]:
    try:
        message = json.loads(line)
    except (json.JSONDecodeError, ValueError) as error:
        raise RequestError("parse_error", "Expected a JSON object") from error
    if not isinstance(message, dict):
        raise RequestError("invalid_request", "Expected a JSON object")
    request_id = message.get("id")
    if isinstance(request_id, bool) or not isinstance(request_id, (int, str)):
        raise RequestError("invalid_request", "id must be an integer or string")
    if not isinstance(message.get("method"), str):
        raise RequestError("invalid_request", "method must be a string", request_id)
    params = message.get("params", {})
    if not isinstance(params, dict):
        raise RequestError("invalid_params", "params must be an object", request_id)
    return request_id, message["method"], params


def count_param(params: dict[str, Any], name: str, default: int, maximum: int,
                minimum: int = 1) -> int:
    value = params.get(name, default)
    if type(value) is not int or not minimum <= value <= maximum:
        raise RequestError("invalid_params", f"{name} must be between {minimum} and {maximum}")
    return value


def iso_time(value: datetime, *, browser: bool = False) -> str:
    value = value.replace(tzinfo=timezone.utc)
    if browser:
        return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return value.isoformat()


class Server:
    def __init__(self, output: Output, sessions: sessionmaker[Session], index_dir: Path,
                 search_factory: Callable[[], Any] | None = None) -> None:
        self.output = output
        self.sessions = sessions
        self.index_dir = index_dir
        self._search_factory = search_factory
        self._searcher: Any = None
        self._search_lock = Lock()
        self._executor = ThreadPoolExecutor(max_workers=2)
        self._slots = BoundedSemaphore(16)
        self._closed = False
        self.stopped = False
        self.handlers = {
            "status": self.status, "files.list": self.list_files, "search": self.search,
            "activity.recent": self.recent_activity, "browser.recent": self.recent_browser,
        }

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._executor.shutdown(wait=True)

    def serve(self, stdin: TextIO) -> None:
        self.output.event("ready", {"protocol": 1, "pid": os.getpid()})
        try:
            for line in stdin:
                if line.strip():
                    self.handle_line(line)
                if self.stopped:
                    break
        finally:
            self.close()

    def handle_line(self, line: str) -> Future | None:
        try:
            request_id, method, params = parse_request(line)
        except RequestError as error:
            self.output.error(error.request_id, error.code, str(error))
            return None
        if method == "shutdown":
            self.close()
            self.output.result(request_id, {"stopped": True})
            self.stopped = True
            return None
        handler = self.handlers.get(method)
        if handler is None:
            self.output.error(request_id, "unknown_method", f"Unknown method: {method}")
            return None
        if self._closed or not self._slots.acquire(blocking=False):
            self.output.error(request_id, "busy", "Too many requests are waiting")
            return None
        return self._executor.submit(self._run, request_id, handler, params)

    def _run(self, request_id: int | str, handler: Callable, params: dict[str, Any]) -> None:
        try:
            self.output.result(request_id, handler(params))
        except RequestError as error:
            self.output.error(request_id, error.code, str(error))
        except Exception:
            traceback.print_exc(file=sys.stderr)
            self.output.error(request_id, "internal_error", "Backend request failed; see stderr")
        finally:
            self._slots.release()

    def status(self, params: dict[str, Any]) -> dict[str, Any]:
        with self.sessions() as database:
            return {
                "files": dict(database.execute(select(File.index_status, func.count()).group_by(File.index_status)).all()),
                "chunks": database.scalar(select(func.count()).select_from(Chunk)),
                "browserResources": database.scalar(select(func.count()).select_from(BrowserResource)),
                "activities": database.scalar(select(func.count()).select_from(DesktopActivity)),
                "fileEvents": database.scalar(select(func.count()).select_from(FileEvent)),
                "browserCaptures": database.scalar(select(func.count()).select_from(BrowserCaptureRecord)),
            }

    def list_files(self, params: dict[str, Any]) -> dict[str, Any]:
        limit = count_param(params, "limit", 100, 1000)
        offset = count_param(params, "offset", 0, 2**31 - 1, minimum=0)
        state = params.get("status")
        if state is not None and state not in ("pending", "processing", "indexed", "failed"):
            raise RequestError("invalid_params", "Unknown file status")
        with self.sessions() as database:
            query = select(File)
            if state is not None:
                query = query.where(File.index_status == state)
            total = database.scalar(select(func.count()).select_from(query.subquery()))
            files = list(database.scalars(query.order_by(File.path, File.id).offset(offset).limit(limit)))
            return {"total": total, "files": [
                {"id": file.id, "path": file.path, "name": Path(file.path).name,
                 "status": file.index_status, "project_id": file.project_id, "error": file.last_error}
                for file in files
            ]}

    def search(self, params: dict[str, Any]) -> dict[str, Any]:
        query = params.get("query")
        if not isinstance(query, str) or not query.strip():
            raise RequestError("invalid_params", "query must be non-empty text")
        k = count_param(params, "k", 5, 50)
        if not (self.index_dir / "current.json").is_file():
            return {"results": [], "warnings": ["No saved index; run the file watcher first."]}
        with self._search_lock:
            if self._searcher is None:
                if self._search_factory is not None:
                    self._searcher = self._search_factory()
                else:
                    from backend.embedding.main import EmbeddingStore
                    from backend.embedding.search import SearchEngine

                    self._searcher = SearchEngine(EmbeddingStore(self.index_dir), self.sessions)
            hits = self._searcher.search(query, k=k, mode="files")
            return {"results": [
                {"file_id": hit.file_id, "path": hit.path, "name": Path(hit.path).name, "score": hit.score,
                 "chunk": {"id": hit.chunk_id, "index": hit.chunk_index, "text": hit.text,
                           "page": hit.page, "heading": hit.heading}}
                for hit in hits
            ], "warnings": list(self._searcher.warnings)}

    def recent_activity(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        limit = count_param(params, "limit", 20, 500)
        with self.sessions() as database:
            # Desktop activities: focus spans and the Linux collector's window events.
            return [{"id": row.id, "occurredAt": iso_time(row.started_at),
                     "endedAt": iso_time(row.ended_at) if row.ended_at else None, "type": row.type,
                     "application": row.application, "name": row.window_title, "fileId": row.file_id,
                     "data": row.data, "segment_id": row.segment_id}
                    for row in database.scalars(select(DesktopActivity).order_by(
                        DesktopActivity.started_at.desc(), DesktopActivity.id.desc()).limit(limit))]

    def recent_browser(self, params: dict[str, Any]) -> list[dict[str, Any]]:
        limit = count_param(params, "limit", 20, 500)
        with self.sessions() as database:
            return [{"resourceId": row.id, "schemaVersion": row.schema_version, "id": row.event_id,
                     "itemId": row.item_id, "mainType": row.main_type, "adapter": row.adapter,
                     "type": row.type, "occurredAt": iso_time(row.occurred_at, browser=True), "url": row.url,
                     "title": row.title, "data": row.data}
                    for row in database.scalars(select(BrowserResource).order_by(BrowserResource.updated_at.desc(), BrowserResource.id.desc()).limit(limit))]


def protocol_stream() -> TextIO:
    # Keep native-library prints out of the JSON protocol as well.
    sys.stdout.flush()
    stream = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8", buffering=1)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    return stream


def main() -> None:
    parser = argparse.ArgumentParser(description="Desktop JSON-lines backend")
    parser.add_argument("--database", type=Path, default=DATABASE_PATH)
    parser.add_argument("--index-dir", type=Path, default=Path(__file__).resolve().parents[1] / "embedding/indexes")
    args = parser.parse_args()
    output = Output(protocol_stream())
    sys.stdin.reconfigure(encoding="utf-8")

    def terminate(signum: int, frame: Any) -> None:
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, terminate)
    engine = create_engine(f"sqlite:///{args.database.resolve()}")
    try:
        initialize_database(engine)
        server = Server(output, sessionmaker(bind=engine), args.index_dir.resolve())
        server.serve(sys.stdin)
    except Exception:
        traceback.print_exc(file=sys.stderr)
        output.event("fatal", {"message": "Could not start the desktop backend; see stderr"})
        raise SystemExit(1)
    finally:
        engine.dispose()
        output.stream.close()


if __name__ == "__main__":
    main()
