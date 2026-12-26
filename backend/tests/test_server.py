"""stdin/stdout server tests: protocol handling, history tables, and a real run as a subprocess."""

import io
import json
import os
import queue
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch
from datetime import datetime, timezone
from pathlib import Path
from threading import Thread
from typing import Any
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.activity.desktop.media import MediaSpan, Track
from backend.activity.desktop.spans import FocusSpan
from backend.context.job import ContextJob
from backend.database.main import Chunk, DesktopActivity, File, initialize_database
from backend.embedding.main import MODEL_DIR
from backend.embedding.search import SearchResult
from backend.server.history import record_file_event, recent_file_events
from backend.server.main import Media, Output, Server, recorder_lock

ROOT: Path = Path(__file__).resolve().parents[2]


class FakeSearch:
    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.calls: list[tuple[str, int, str]] = []


    def search(self, query: str, k: int, mode: str) -> list[SearchResult]:
        self.calls.append((query, k, mode))
        return [SearchResult(0.81234, 7, 70, 2, "/notes/offside.txt", "An attacker is offside...", None, "Rules")]

    def linked(self, query: str, hits: list[SearchResult]) -> None:
        return None


class FakeTracking:
    """Stands in for the server's Tracking and Media parts."""

    available: bool = True

    def __init__(self) -> None:
        self.state: str = "running"


    def pause(self) -> None:
        self.state = "paused"


    def resume(self) -> None:
        self.state = "running"


    def stop(self) -> None:
        self.state = "stopped"


    def status(self) -> dict[str, Any]:
        return {"state": self.state, "warnings": []}


class ServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        engine = create_engine(f"sqlite:///{Path(self.temporary.name) / 'test.db'}")
        initialize_database(engine)
        self.sessions = sessionmaker(bind=engine)
        self.stream = io.StringIO()
        self.search = FakeSearch()
        self.server = Server(Output(self.stream), self.sessions, self.search)


    def tearDown(self) -> None:
        self.server.close()
        self.temporary.cleanup()


    def messages(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.stream.getvalue().splitlines()]


    def call(self, request: dict[str, Any] | str) -> dict[str, Any]:
        future = self.server.handle_line(request if isinstance(request, str) else json.dumps(request))
        if future is not None:
            future.result(timeout=10)
        return self.messages()[-1]


    def test_graph_includes_isolated_files_and_all_links(self):
        from backend.database.main import Link
        with self.sessions.begin() as db:
            db.add_all([File(id=i, hash=str(i), path=f"/demo/{i}.txt", index_status="indexed") for i in (1,2,3)])
            db.flush()
            db.add(Link(source_id=1, target_id=2, decision="suggested",
                        explanation="Related content", source_hash="1", target_hash="2"))
        result = self.call({"id": 1, "method": "files.graph"})["result"]
        self.assertEqual(len(result["files"]), 3)
        self.assertEqual(len(result["links"]), 1)
        self.assertEqual(result["links"][0]["explanation"], "Related content")

    def test_index_changes_coalesce_and_recover_without_waiting_for_review(self):
        from threading import Event
        from unittest.mock import patch
        from backend.database.main import File, LinkRequest
        from backend.server.jobs import USER
        self.server.jobs.resources = lambda: {"optionalAllowed": True}
        with self.sessions.begin() as db:
            db.add(File(id=1, hash="one", path="/a.txt", index_status="indexed"))
            db.flush()
            db.add(LinkRequest(file_id=1, digest="one"))
        entered, release = Event(), Event()
        versions = []
        def validate(job, sessions, search, key, version):
            versions.append(version)
            entered.set()
            release.wait(3)
        with patch("backend.server.main.background.link", validate):
            self.server._enqueue_links()
            self.assertTrue(entered.wait(2))
            for version in ("two", "three", "three"):
                with self.sessions.begin() as db:
                    db.get(LinkRequest, 1).digest = version
                self.server._enqueue_links()
            release.set()
            self.assertTrue(self.server._links_pending.wait(2))
            self.server._enqueue_links()
            self.server._enqueue_links()
            # A dependent barrier waits even if the last job has already completed.
            with self.server.jobs.condition:
                pending = list(self.server.jobs.active.values())
            self.server.jobs.submit("barrier", USER, lambda _: None, pending).future.result(3)
            self.assertEqual(versions, ["one", "three"])

    def test_versioned_link_decisions(self):
        from backend.database.main import File, Link
        with self.sessions.begin() as db:
            db.add_all([File(id=i, hash=str(i), path=f"/{i}.txt", index_status="indexed") for i in (1, 2)])
            db.flush()
            db.add(Link(source_id=1, target_id=2, source_hash="1", target_hash="2", decision="suggested"))
        listing = {"id": 1, "method": "links.list"}
        [row] = self.call(listing)["result"]["links"]
        self.assertTrue(row["current"])
        params = dict(source=1, target=2, versions=row["versions"], decision="rejected")
        decide = {"id": 2, "method": "links.decide", "params": params}
        with self.sessions.begin() as db:
            db.get(File, 2).hash = "new"
        self.assertEqual(self.call(listing)["result"]["links"], [])
        self.assertEqual(self.call(decide)["error"]["code"], "invalid_params")
        with self.sessions.begin() as db:
            db.get(Link, (1, 2)).target_hash = "new"
        self.assertEqual(self.call(decide)["error"]["code"], "invalid_params")
        params["versions"] = ["1", "new"]
        self.assertEqual(self.call(decide)["result"]["decision"], "rejected")
        self.assertEqual(self.call(listing)["result"]["links"][0]["decision"], "rejected")

    def test_contexts_are_listed_built_and_edited(self) -> None:
        listing = self.call({"id": 1, "method": "contexts.list"})["result"]
        self.assertEqual(listing, {"contexts": [], "unassigned": {"segments": 0, "seconds": 0}, "job": {"state": "off"}})
        # only the recording backend builds segments
        self.assertEqual(self.call({"id": 2, "method": "contexts.refresh"})["error"]["code"], "unavailable")
        for request in ({"method": "contexts.segments"}, {"method": "contexts.segments", "params": {"contextId": True}},
                        {"method": "contexts.rename", "params": {"id": 4, "name": "x"}},
                        {"method": "segments.move", "params": {"id": 1}}):
            self.assertEqual(self.call({"id": 3, **request})["error"]["code"], "invalid_params", request)

        started = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
        with self.sessions.begin() as db:
            db.add(DesktopActivity(platform="darwin", application="Terminal", type="active", started_at=started,
                                   window_title="core — python3 -m backend.server — 120×40",
                                   ended_at=started.replace(minute=20)))
        words = lambda texts: [[0.0, 1.0] if "Passport" in text else [1.0, 0.0] for text in texts]
        self.server.contexts = ContextJob(self.sessions, words, "test", on_update=self.server.on_contexts_updated)
        first = self.call({"id": 40, "method": "contexts.refresh"})["result"]
        self.assertTrue(first["deferredLatest"])
        self.assertEqual(first["contextsOpened"], 0)
        with self.sessions.begin() as db:
            db.add(DesktopActivity(platform="darwin", application="Mail", type="active",
                                   window_title="Passport renewal", started_at=started.replace(minute=45),
                                   ended_at=started.replace(minute=46)))
        from backend.context.review import Choice
        choice = Choice.model_validate(dict(action="new", name="core", reason="Building Core",
                                            continuation="Implement and test the server across releases"))
        with patch("backend.context.review.tools.structured", return_value=choice):
            built = self.call({"id": 4, "method": "contexts.refresh"})["result"]
        self.assertEqual(built["contextsOpened"], 1)
        self.assertEqual(self.messages()[-2]["event"], "contexts.updated")
        [context] = self.call({"id": 5, "method": "contexts.list"})["result"]["contexts"]
        self.assertEqual((context["name"], context["status"], context["seconds"], context["anchors"]),
                         ("core", "provisional", 1200, ["folder:core"]))
        [segment] = self.call({"id": 6, "method": "contexts.segments", "params": {"contextId": context["id"]}})["result"]["segments"]
        self.assertEqual((segment["title"], segment["assignment"]["method"]), ("core: python3 -m backend.server", "new"))
        self.assertEqual(self.call({"id": 7, "method": "contexts.confirm", "params": {"id": context["id"]}})["result"],
                         {"id": context["id"], "status": "active"})
        self.assertEqual(self.messages()[-2], {"event": "contexts.updated", "data": {"edit": "confirm_context"}})


    def test_status_counts_files_and_reports_components(self) -> None:
        self.assertEqual(self.call({"id": 1, "method": "status"}), {"id": 1, "result": {
            "files": {}, "chunks": 0, "browserResources": 0, "watching": {"state": "off"}, "tracking": {"state": "off"},
            "media": {"state": "off"}, "browser": {"state": "off"}, "contexts": {"state": "off"},
        }})


    def test_search_returns_files_with_their_best_chunk(self) -> None:
        reply = self.call({"id": "a", "method": "search", "params": {"query": "offside"}})

        self.assertEqual(self.search.calls, [("offside", 5, "files")])
        self.assertEqual(reply, {"id": "a", "result": {"warnings": [], "results": [{
            "file_id": 7, "path": "/notes/offside.txt", "name": "offside.txt", "score": 0.8123,
            "chunk": {"id": 70, "index": 2, "page": None, "heading": "Rules", "text": "An attacker is offside..."},
        }]}})


    def test_bad_requests_get_error_codes(self) -> None:
        cases: list[tuple[Any, Any, str]] = [
            ("not json", None, "parse_error"),
            ([1, 2], None, "invalid_request"),
            ({"method": "status"}, None, "invalid_request"),
            ({"id": True, "method": "status"}, None, "invalid_request"),
            ({"id": 3, "params": {}}, 3, "invalid_request"),
            ({"id": 4, "method": "status", "params": [1]}, 4, "invalid_params"),
            ({"id": 5, "method": "files.delete"}, 5, "unknown_method"),
            ({"id": 6, "method": "search", "params": {"query": "  "}}, 6, "invalid_params"),
            ({"id": 7, "method": "search", "params": {"query": "x", "k": 0}}, 7, "invalid_params"),
            ({"id": 8, "method": "search", "params": {"query": "x", "k": True}}, 8, "invalid_params"),
            ({"id": 9, "method": "files.recent", "params": {"limit": 501}}, 9, "invalid_params"),
            ({"id": 10, "method": "tracking.pause"}, 10, "unavailable"),
            ({"id": 11, "method": "files.list", "params": {"offset": -1}}, 11, "invalid_params"),
            ({"id": 12, "method": "files.list", "params": {"limit": 1001}}, 12, "invalid_params"),
            ({"id": 13, "method": "files.list", "params": {"status": 5}}, 13, "invalid_params"),
        ]
        for request, request_id, code in cases:
            with self.subTest(request=request):
                reply = self.call(request if isinstance(request, str) else json.dumps(request))
                self.assertEqual((reply["id"], reply["error"]["code"]), (request_id, code))


    def test_too_many_waiting_requests_are_busy(self) -> None:
        server = Server(Output(self.stream), self.sessions, max_pending=0)
        server.handle_line(json.dumps({"id": 1, "method": "status"}))
        server.close()

        self.assertEqual(self.messages()[-1]["error"]["code"], "busy")


    def test_only_lasting_file_events_are_recorded(self) -> None:
        for status in ("unchanged", "retry", "ignored", "indexed", "moved", "deleted", "failed"):
            record_file_event(self.sessions, {"name": "a.txt", "path": "/a.txt", "status": status,
                                              "old_path": "/old.txt" if status == "moved" else None})

        events = recent_file_events(self.sessions, 10)
        self.assertEqual([e["status"] for e in events], ["failed", "deleted", "moved", "indexed"])
        self.assertEqual(events[2]["old_path"], "/old.txt")
        # Local time with this computer's UTC offset, e.g. 2026-10-28T18:12:01+03:00.
        self.assertEqual(datetime.fromisoformat(events[0]["occurred_at"]).utcoffset(),
                         datetime.now().astimezone().utcoffset())


    def test_files_list_pages_through_known_files_by_path(self) -> None:
        on_disk = Path(self.temporary.name).resolve() / "notes.md"
        on_disk.write_text("hello")
        with self.sessions.begin() as database:
            database.add_all([
                File(id=1, path="/gone/b.txt", hash="h1", index_status="indexed"),
                File(id=2, path=str(on_disk), hash="h2", index_status="indexed"),
                File(id=3, path="/gone/a.pdf", hash="h3", index_status="failed", last_error="encrypted PDF"),
            ])
            database.flush()  # files first: chunks refer to them (foreign keys are enforced)
            database.add_all([Chunk(file_id=2, chunk_index=0), Chunk(file_id=2, chunk_index=1),
                              Chunk(file_id=1, chunk_index=0)])

        everything = self.call({"id": 1, "method": "files.list"})["result"]
        second = self.call({"id": 2, "method": "files.list", "params": {"limit": 1, "offset": 1}})["result"]
        failed = self.call({"id": 3, "method": "files.list", "params": {"status": "failed"}})["result"]

        self.assertEqual(everything["total"], 3)
        self.assertEqual([(f["name"], f["status"], f["chunks"]) for f in everything["files"]],
                         [("a.pdf", "failed", 0), ("b.txt", "indexed", 1), ("notes.md", "indexed", 2)])
        missing, _, present = everything["files"]
        self.assertEqual((missing["error"], missing["size"], missing["modified_at"]), ("encrypted PDF", None, None))
        self.assertEqual(present["size"], 5)
        self.assertEqual(datetime.fromisoformat(present["modified_at"]).utcoffset(),
                         datetime.now().astimezone().utcoffset())
        self.assertEqual((second["total"], [f["name"] for f in second["files"]]), (3, ["b.txt"]))
        self.assertEqual((failed["total"], [f["name"] for f in failed["files"]]), (1, ["a.pdf"]))


    def test_pending_lists_queued_and_processing_files_and_queued_is_one_event(self) -> None:
        with self.sessions.begin() as database:
            database.add_all([
                File(id=1, path="/q/a.txt", hash="", index_status="pending"),
                File(id=2, path="/q/b.txt", hash="h2", index_status="processing"),
                File(id=3, path="/q/c.txt", hash="h3", index_status="indexed"),
            ])
        pending = self.call({"id": 1, "method": "files.list", "params": {"status": "pending"}})["result"]
        self.assertEqual([f["name"] for f in pending["files"]], ["a.txt", "b.txt"])
        self.server.on_file_result({"status": "queued", "count": 2, "name": "", "path": ""})
        events = [m for m in self.messages() if "event" in m]
        self.assertEqual([(m["event"], m["data"]) for m in events], [("file.queued", {"count": 2})])


    def test_watcher_results_are_recorded_and_sent(self) -> None:
        with self.sessions.begin() as database:
            database.add(File(id=3, path="/a.txt", hash="h", index_status="indexed"))
        self.server.on_file_result({"name": "a.txt", "path": "/a.txt", "status": "unchanged", "file_id": 3})
        self.server.on_file_result({"name": "a.txt", "path": "/a.txt", "status": "indexed", "file_id": 3, "chunks": 2})

        events = [m for m in self.messages() if "event" in m]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event"], "file.event")
        self.assertEqual({k: events[0]["data"][k] for k in ("status", "path", "file_id", "chunks", "name")},
                         {"status": "indexed", "path": "/a.txt", "file_id": 3, "chunks": 2, "name": "a.txt"})
        recent = self.call({"id": 1, "method": "files.recent", "params": {"limit": 5}})["result"]
        self.assertEqual([(e["status"], e["file_id"]) for e in recent], [("indexed", 3)])


    def test_spans_are_recorded_and_sent(self) -> None:
        start = datetime(2026, 10, 28, 9, 0, tzinfo=timezone.utc)
        span = FocusSpan("macos", "Preview", "com.apple.Preview", "report.pdf", "/docs/report.pdf",
                         start, start.replace(minute=7), "switch")
        self.server.on_span(span)

        event = self.messages()[-1]
        self.assertEqual(event["event"], "activity.span")
        self.assertEqual({k: event["data"][k] for k in ("kind", "app_name", "document_path", "duration_seconds", "end_reason")},
                         {"kind": "active", "app_name": "Preview", "document_path": "/docs/report.pdf",
                          "duration_seconds": 420, "end_reason": "switch"})
        recent = self.call({"id": 1, "method": "activity.recent"})["result"]
        self.assertEqual(recent, [event["data"]])


    def test_only_one_backend_records_to_a_database(self) -> None:
        database = Path(self.temporary.name) / "core.db"
        first, reason = recorder_lock(database)
        self.assertIsNotNone(first)
        self.assertIsNone(reason)
        try:
            second, reason = recorder_lock(database)
            self.assertIsNone(second)
            self.assertIn(f"pid {os.getpid()}", reason)
            other, _ = recorder_lock(Path(self.temporary.name) / "other.db")  # another database: its own lock
            self.assertIsNotNone(other)
            other.close()
        finally:
            first.close()
        again, _ = recorder_lock(database)   # released with its holder
        self.assertIsNotNone(again)
        again.close()
        self.server.recording_elsewhere = reason
        status = self.call({"id": 1, "method": "status"})["result"]
        self.assertEqual(status["tracking"], {"state": "off", "reason": reason})
        self.assertEqual(self.call({"id": 2, "method": "tracking.pause"})["error"]["message"], reason)


    def test_ask_answers_from_passages_with_numbered_sources(self) -> None:
        with patch("backend.AI.llm.generate_response", return_value="Nearer the goal line [1].") as generate:
            reply = self.call({"id": 1, "method": "ask", "params": {"query": "When is a player offside?", "k": 3}})
        self.assertEqual(self.search.calls, [("When is a player offside?", 3, "chunks")])
        result = reply["result"]
        self.assertEqual((result["answer"], result["cited"]), ("Nearer the goal line [1].", [1]))
        self.assertEqual({k: result["sources"][0][k] for k in ("number", "name", "heading", "file_id")},
                         {"number": 1, "name": "offside.txt", "heading": "Rules", "file_id": 7})
        self.assertIn("[1] offside.txt, Rules", generate.call_args.args[0][1]["content"])
        self.assertEqual(result["basis"], "files")
        with patch("backend.AI.llm.generate_response", return_value="Canberra.") as generate:
            general = self.call({"id": 2, "method": "ask", "params": {"query": "Capital of Australia?", "files_only": False}})
        self.assertEqual((general["result"]["answer"], general["result"]["basis"]), ("Canberra.", "general"))
        self.assertEqual(generate.call_count, 2)  # the files first, then general knowledge
        self.assertEqual(len(self.search.calls), 2)
        history = [{"question": "Capital of Australia?", "answer": "Canberra."}]
        with patch("backend.AI.llm.generate_response", return_value="About 400,000.") as generate:
            follow = self.call({"id": 3, "method": "ask", "params": {
                "query": "How many people live there?", "files_only": False, "history": history}})
        self.assertEqual(follow["result"]["answer"], "About 400,000.")
        self.assertEqual(generate.call_args.args[0][1:3], [{"role": "user", "content": "Capital of Australia?"},
                                                            {"role": "assistant", "content": "Canberra."}])
        self.assertEqual(len(self.search.calls), 3)

    def test_automatic_file_selection(self):
        def ask(query, **params):
            return self.call(dict(id=5, method="ask", params=dict(query=query, files_only=False, **params)))["result"]
        with patch("backend.AI.llm.generate_response", return_value="Offside [1]") as generate:
            self.assertEqual(ask("What does rules.pdf say?")["basis"], "files")
            self.assertEqual(generate.call_count, 1)  # searched without asking the model where to look
        with patch("backend.AI.llm.generate_response", return_value="Direct answer"):
            self.assertEqual(ask("Without using my files, explain offside")["basis"], "general")
        self.assertEqual(len(self.search.calls), 1)
        self.assertEqual(ask("List my files")["basis"], "inventory")
        with patch("backend.AI.llm.generate_response", return_value="NOT_FOUND"):
            strict = self.call(dict(id=6, method="ask", params=dict(query="Anything?", general=True, files_only=True)))
        self.assertEqual(strict["error"]["code"], "invalid_params")

    def test_ask_reports_a_missing_model_and_bad_questions(self) -> None:
        with patch("backend.AI.llm.generate_response", side_effect=FileNotFoundError("Download the GGUF first")):
            missing = self.call({"id": 1, "method": "ask", "params": {"query": "Anything?"}})
        self.assertEqual(missing["error"]["code"], "unavailable")
        self.assertIn("GGUF", missing["error"]["message"])
        self.assertEqual(self.call({"id": 2, "method": "ask", "params": {"query": " "}})["error"]["code"], "invalid_params")
        self.assertEqual(self.call({"id": 3, "method": "ask", "params": {"query": "Q?", "files_only": "no"}})["error"]["code"],
                         "invalid_params")
        self.assertEqual(self.call({"id": 5, "method": "ask", "params": {"query": "Q?", "general": 1}})["error"]["code"],
                         "invalid_params")
        for history in ("Q?", [{"question": "Q?"}], [["Q?", "A."]]):
            self.assertEqual(self.call({"id": 4, "method": "ask", "params": {"query": "Q?", "history": history}})["error"]["code"],
                             "invalid_params")


    def test_older_focus_spans_move_to_desktop_activities(self) -> None:
        # focus_spans as created before idle spans existed: no "kind".
        engine = create_engine(f"sqlite:///{Path(self.temporary.name) / 'old.db'}")
        with engine.begin() as connection:
            connection.exec_driver_sql(
                "CREATE TABLE focus_spans (id INTEGER PRIMARY KEY AUTOINCREMENT, platform VARCHAR, app_name VARCHAR,"
                " app_id VARCHAR, window_title VARCHAR, document_path VARCHAR, started_at VARCHAR, ended_at VARCHAR,"
                " duration_seconds INTEGER, end_reason VARCHAR)"
            )
            connection.exec_driver_sql(
                "INSERT INTO focus_spans (platform, app_name, started_at, ended_at, duration_seconds, end_reason)"
                " VALUES ('macos', 'Preview', '2026-10-28T13:00:00+03:00', '2026-10-28T13:05:00+03:00', 300, 'switch')"
            )
        initialize_database(engine)

        with engine.connect() as connection:
            self.assertEqual(
                connection.exec_driver_sql(
                    "SELECT application, type, started_at, ended_at FROM desktop_activities").all(),
                [("Preview", "active", "2026-10-28 10:00:00.000000", "2026-10-28 10:05:00.000000")],
            )
            # The original rows stay as an archive.
            self.assertEqual(connection.exec_driver_sql("SELECT count(*) FROM legacy_focus_spans").scalar(), 1)
        engine.dispose()


    def test_tracking_pause_and_resume_cover_windows_and_media(self) -> None:
        self.server.tracking = FakeTracking()
        self.server.media = FakeTracking()

        paused = self.call({"id": 1, "method": "tracking.pause"})["result"]
        resumed = self.call({"id": 2, "method": "tracking.resume"})["result"]

        self.assertEqual((paused["tracking"]["state"], paused["media"]["state"]), ("paused", "paused"))
        self.assertEqual((resumed["tracking"]["state"], resumed["media"]["state"]), ("running", "running"))


    def test_media_spans_are_recorded_and_sent(self) -> None:
        start = datetime(2026, 10, 29, 16, 0, tzinfo=timezone.utc)
        track = Track("Song A", "Artist", "Album", "spotify:track:a")
        self.server.on_media_span(MediaSpan("macos", "Spotify", "com.spotify.client", track,
                                            start, start.replace(minute=3, second=35), "track_change"))

        event = self.messages()[-1]
        self.assertEqual(event["event"], "media.span")
        self.assertEqual({k: event["data"][k] for k in ("app_name", "title", "artist", "duration_seconds", "end_reason")},
                         {"app_name": "Spotify", "title": "Song A", "artist": "Artist",
                          "duration_seconds": 215, "end_reason": "track_change"})
        self.assertEqual(self.call({"id": 1, "method": "media.recent", "params": {"limit": 5}})["result"],
                         [event["data"]])


    def test_media_now_and_live_playing_events(self) -> None:
        playing = {"app_name": "Spotify", "app_id": "com.spotify.client", "title": "Song A", "artist": "Artist",
                   "album": "Album", "track_id": "spotify:track:a", "started_at": "2026-10-29T16:00:00+03:00",
                   "seconds": 42}
        unavailable = self.call({"id": 1, "method": "media.now"})
        self.server.media = FakeTracking()
        self.server.media.now = lambda: [playing]
        now = self.call({"id": 2, "method": "media.now"})
        self.server.on_media_playing(playing)

        self.assertEqual(unavailable["error"]["code"], "unavailable")
        self.assertEqual(now["result"], {"playing": [playing], "media": {"state": "running", "warnings": []}})
        self.assertEqual(self.messages()[-1], {"event": "media.playing", "data": playing})


    def test_shutdown_answers_then_refuses_new_requests(self) -> None:
        self.assertEqual(self.call({"id": 1, "method": "shutdown"}), {"id": 1, "result": {"stopped": True}})
        self.assertTrue(self.server.stopped.is_set())
        self.assertEqual(self.call({"id": 2, "method": "status"})["error"]["code"], "busy")


    def test_serve_sends_ready_and_stops_at_end_of_input(self) -> None:
        self.server.serve(io.StringIO('{"id": 1, "method": "status"}\n\n'))

        messages = self.messages()
        self.assertEqual(messages[0]["event"], "ready")
        self.assertEqual(messages[0]["data"]["protocol"], 1)
        self.assertEqual(messages[1]["id"], 1)


@unittest.skipUnless(sys.platform == "darwin", "macOS only")
class MediaServingTests(unittest.TestCase):
    def test_player_announcements_reach_the_protocol_while_serving(self) -> None:
        # serve() reads stdin on a thread and pumps the main run loop, where macOS delivers
        # the announcements. A name of our own, so no real Spotify listener sees the test.
        name = f"com.localsecondbrain.test.Playback.{os.getpid()}"
        with tempfile.TemporaryDirectory() as temporary:
            engine = create_engine(f"sqlite:///{Path(temporary) / 'test.db'}")
            initialize_database(engine)
            stream = io.StringIO()
            server = Server(Output(stream), sessionmaker(bind=engine))
            server.media = Media(server.on_media_span, server.on_media_playing)
            server.media.listener.players = {name: ("Spotify", "com.spotify.client")}
            server.media.tracker.is_running = lambda app_id: True  # Spotify itself need not run
            read, write = os.pipe()

            def announce(state: str) -> None:
                post = ("from Foundation import NSDistributedNotificationCenter as C; "
                        "C.defaultCenter().postNotificationName_object_userInfo_deliverImmediately_("
                        f"{name!r}, None, {{'Name': 'Song A', 'Artist': 'Artist', 'Player State': {state!r}}}, True)")
                subprocess.run([sys.executable, "-c", post], check=True, timeout=60)

            def play_then_stop() -> None:
                announce("Playing")
                time.sleep(2)
                os.write(write, b'{"id": 2, "method": "media.now"}\n')
                time.sleep(2)
                announce("Paused")
                time.sleep(1)
                os.write(write, b'{"id": 1, "method": "shutdown"}\n')
                os.close(write)

            Thread(target=play_then_stop, daemon=True).start()
            with os.fdopen(read, "r") as stdin:
                server.serve(stdin)
            engine.dispose()

        messages = [json.loads(line) for line in stream.getvalue().splitlines()]
        spans = [m["data"] for m in messages if m.get("event") == "media.span"]
        now = next(m["result"] for m in messages if m.get("id") == 2)
        self.assertEqual(messages[0]["data"]["media"]["state"], "running")
        self.assertEqual([m.get("event") or m["id"] for m in messages[1:]], ["media.playing", 2, "media.span", 1])
        self.assertEqual([(p["app_name"], p["title"]) for p in now["playing"]], [("Spotify", "Song A")])
        self.assertEqual([(s["app_name"], s["title"], s["end_reason"]) for s in spans], [("Spotify", "Song A", "pause")])
        self.assertGreaterEqual(spans[0]["duration_seconds"], 3)
        self.assertEqual(messages[-1], {"id": 1, "result": {"stopped": True}})


class ProtocolStreamTests(unittest.TestCase):
    def test_stray_output_goes_to_stderr(self) -> None:
        code = (
            "import os, sys\n"
            "from backend.server.main import protocol_stream\n"
            "stream = protocol_stream()\n"
            "print('stray print')\n"
            "os.write(1, b'native write\\n')\n"
            "stream.write('{\"event\": \"ready\", \"data\": {}}\\n')\n"
        )
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)

        self.assertEqual(result.stdout, '{"event": "ready", "data": {}}\n')
        self.assertIn("stray print", result.stderr)
        self.assertIn("native write", result.stderr)


@unittest.skipUnless((MODEL_DIR / "onnx" / "model.onnx").is_file(), "needs the local BGE model")
class ServerProcessTests(unittest.TestCase):
    def test_indexes_a_file_and_finds_it_over_stdin_stdout(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            # Resolved, and not under a hidden folder: the watcher skips those.
            root = Path(temporary).resolve()
            (root / "watch").mkdir()
            (root / "watch" / "offside.txt").write_text(
                "The offside rule: an attacker is offside when nearer to the goal line than both "
                "the ball and the second-last defender.\n"
            )
            with socket.socket() as probe:   # a free port for the browser receiver
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            process = subprocess.Popen(
                [sys.executable, "-m", "backend.server.main", "--database", str(root / "test.db"),
                 "--index-dir", str(root / "indexes"), "--watch", str(root / "watch"), "--no-tracking",
                 "--browser-port", str(port)],
                cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", bufsize=1,
            )
            lines: queue.Queue[str] = queue.Queue()
            Thread(target=lambda: [lines.put(line) for line in process.stdout], daemon=True).start()

            def next_message(match: Any) -> dict[str, Any]:
                while True:
                    message = json.loads(lines.get(timeout=60))
                    if match(message):
                        return message

            def send(request: dict[str, Any]) -> None:
                process.stdin.write(json.dumps(request) + "\n")
                process.stdin.flush()

            try:
                self.assertEqual(next_message(lambda m: True)["event"], "ready")
                indexed = next_message(lambda m: m.get("event") == "file.event")
                send({"id": 1, "method": "search", "params": {"query": "when is a player offside", "k": 3}})
                found = next_message(lambda m: m.get("id") == 1)
                # The extension's receiver runs in the same process: a capture arrives as an event.
                body = json.dumps({
                    "schemaVersion": 1, "id": str(uuid4()), "itemId": "a" * 64, "mainType": "item",
                    "adapter": "medium", "type": "article_viewed", "occurredAt": "2026-11-02T10:00:00.000Z",
                    "url": "https://medium.com/test-123", "title": "Test article", "data": {"content": "Text"},
                }).encode()
                post = urllib.request.Request(f"http://127.0.0.1:{port}/events", data=body, method="POST", headers={
                    "Content-Type": "application/json", "X-Second-Brain": "browser-extension"})
                for attempt in range(50):   # "ready" comes before the receiver listens
                    try:
                        saved = json.loads(urllib.request.urlopen(post, timeout=5).read())
                        break
                    except urllib.error.URLError:
                        time.sleep(0.1)
                captured = next_message(lambda m: m.get("event") == "browser.capture")
                send({"id": 3, "method": "status"})
                browser = next_message(lambda m: m.get("id") == 3)["result"]["browser"]
                send({"id": 2, "method": "shutdown"})
                stopped = next_message(lambda m: m.get("id") == 2)
                self.assertEqual(process.wait(timeout=30), 0)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                process.stdin.close()
                process.stdout.close()

        self.assertEqual((indexed["data"]["status"], indexed["data"]["name"]), ("indexed", "offside.txt"))
        self.assertEqual([hit["name"] for hit in found["result"]["results"]], ["offside.txt"])
        self.assertIn("second-last defender", found["result"]["results"][0]["chunk"]["text"])
        self.assertEqual(stopped["result"], {"stopped": True})
        self.assertEqual(captured["data"], {"resourceId": saved["resourceId"], "updated": True})
        self.assertEqual(browser, {"state": "running", "port": port})


if __name__ == "__main__":
    unittest.main()
