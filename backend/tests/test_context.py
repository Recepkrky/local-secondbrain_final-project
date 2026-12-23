"""The context pipeline (backend/context): items, threads, decisions, a run over a database, and edits."""
import re
import tempfile
import unittest
import zlib
from unittest.mock import Mock
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.context import queries
from backend.context.comparison import pipeline
from backend.context.comparison.flow import ContextView, Draft, decide, groups_to_open, threads
from backend.context.items import HOME, Item, Rows, build_items, describe_window, generic_terminal_titles
from backend.database.main import (
    BrowserCaptureRecord, BrowserResource, Context, DesktopActivity, MediaSpanRecord, Segment, initialize_database,
)

MODEL = "test-model"
BASE = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


def encode(texts: list[str]) -> np.ndarray:
    """Bag of words: texts that share words are similar, texts that do not are orthogonal."""
    vectors = np.zeros((len(texts), 512), dtype=np.float32)
    for row, text in enumerate(texts):
        for word in re.findall(r"\w+", text.lower()):
            vectors[row, zlib.crc32(word.encode()) % 512] += 1.0
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    return vectors / np.where(norms == 0, 1, norms)


def item(text: str, start: int, minutes: float, anchors: set[str] | None = None, weak: bool = False,
         app: str = "Terminal") -> Item:
    begin = BASE + timedelta(minutes=start)
    result = Item(begin, begin + timedelta(minutes=minutes), "span", "desktop", app, text, anchors or set(),
                  [("desktop_activities", start)], weak=weak)
    result.vec = encode([text])[0]
    return result


class ItemTests(unittest.TestCase):

    def test_titles_become_content_without_template_words(self) -> None:
        self.assertEqual(describe_window("Terminal", "core — ✳ fix the tests — claude — 120×40"),
                         ("core: fix the tests, claude", {"folder:core"}, "Terminal"))
        self.assertEqual(describe_window("Code", "main.py — core")[:2], ("core: main.py", {"folder:core"}))
        self.assertEqual(describe_window("Google Chrome", "(3) Israel vs Turkey - YouTube - Ses çalıyor - Google Chrome - Ada")[0::2],
                         ("Israel vs Turkey", "YouTube"))
        self.assertIsNone(describe_window("Google Chrome", "New Tab - Google Chrome"))
        self.assertEqual(describe_window("Önizleme", "paper.pdf – Sayfa 3 / 22")[:2], ("paper.pdf", {"doc:paper.pdf"}))

    def test_a_task_title_seen_under_several_folders_is_not_a_topic(self) -> None:
        generic = generic_terminal_titles(["a — inspect the folder — claude", "b — inspect the folder — claude",
                                           "a — write the report — claude"])
        self.assertEqual(generic, frozenset({"inspect the folder, claude"}))
        self.assertEqual(describe_window("Terminal", "b — inspect the folder — claude", generic)[0], "b")

    def test_email_captures_are_named_by_their_subject(self) -> None:
        from backend.context.items import describe_capture
        outlook = describe_capture("outlook", "email_viewed", "Posta - Recep KARAKAYA - Outlook",
                                   {"subject": "Final exam date"})
        self.assertEqual(outlook[0], "Final exam date")
        self.assertEqual(outlook[3], "Outlook")
        sent = describe_capture("outlook", "email_send_clicked", "Posta - Recep KARAKAYA - Outlook", {"subject": "CDTP"})
        self.assertEqual((sent[0], sent[3]), ("CDTP", "Outlook, sent"))
        gmail = describe_capture("gmail", "email_viewed", "Randevu - me@example.com - Gmail", {"subject": "Randevu"})
        self.assertEqual((gmail[0], gmail[3]), ("Randevu", "Gmail"))

    def test_noise_is_reported_and_captures_enrich_their_window(self) -> None:
        at = BASE.replace(tzinfo=None)
        rows = Rows(
            desktop=[
                {"id": 1, "application": "desktop", "window_title": "desktop", "type": "active",
                 "started_at": at, "ended_at": at + timedelta(minutes=2)},
                {"id": 2, "application": "Safari", "window_title": "Gear Compared - YouTube", "type": "active",
                 "started_at": at, "ended_at": at + timedelta(seconds=3)},
                {"id": 3, "application": "Google Chrome", "window_title": "Gear Compared - YouTube - Google Chrome",
                 "type": "active", "started_at": at, "ended_at": at + timedelta(minutes=4)},
                {"id": 4, "application": "Terminal", "window_title": "x", "type": "idle",
                 "started_at": at, "ended_at": at + timedelta(minutes=9)},
            ],
            captures=[{"id": "c1", "occurred_at": at + timedelta(minutes=1), "adapter": "youtube", "type": "video_watched",
                       "title": "YouTube", "data": {"data": {"videoTitle": "Gear Compared", "channelName": "Statewide"}}}],
        )
        built = build_items(rows)
        self.assertEqual(built.noise, {("desktop_activities", 1): "Core's own window",
                                       ("desktop_activities", 4): "idle"})
        brief, window = built.items
        self.assertEqual(brief.seconds, 3)
        self.assertEqual((window.text, window.label), ("Gear Compared — Statewide", "YouTube"))
        self.assertEqual(window.refs, [("desktop_activities", 3), ("browser_captures", "c1")])  # counted once


class FlowTests(unittest.TestCase):

    def test_a_home_folder_shell_joins_the_sessions_project(self) -> None:
        project = item("core: python server", 0, 10, {"folder:core"})
        video = item("Israel vs Turkey", 12, 5, app="Google Chrome")
        shell = item(f"{HOME}: claude", 14, 20, weak=True)
        groups = threads([project, video, shell])
        core = next(group for group in groups if project in group)
        self.assertIn(shell, core)
        draft = Draft(core)
        self.assertEqual(draft.anchor, "folder:core")
        self.assertAlmostEqual(float(draft.centroid @ project.vec), 1.0, places=5)  # the shell has no say in the topic

    def test_decisions(self) -> None:
        core = ContextView(1)
        core.add(encode(["core python server"])[0], 900, "folder:core", False)
        videos = ContextView(2)
        videos.add(encode(["israel turkey war"])[0], 900, None, False)
        contexts = [core, videos]
        rule = decide(encode(["anything"])[0], "folder:core", 60, contexts, True)
        self.assertEqual((rule.context_id, rule.method), (1, "rule"))
        # another project folder is another context even when the titles look alike
        other = decide(encode(["core python server"])[0], "folder:homework", 900, contexts, True)
        self.assertEqual((other.context_id, other.method), (None, "new"))
        similar = decide(encode(["israel turkey war"])[0], None, 60, contexts, True)
        self.assertEqual((similar.context_id, similar.method), (2, "similarity"))
        short = decide(encode(["cooking pasta"])[0], None, 300, contexts, True)
        self.assertEqual((short.context_id, short.method, short.reason), (None, None, "too short to open a context"))
        # the user split the folder's work: the closest of the two, never a third context
        report = ContextView(3)
        report.add(encode(["core thesis report latex"])[0], 900, "folder:core", False)
        split = decide(encode(["thesis report"])[0], "folder:core", 900, [*contexts, report], True)
        self.assertEqual((split.context_id, split.method), (3, "rule"))

    def test_similar_unassigned_segments_open_a_context_together(self) -> None:
        pool = [("a", encode(["pasta recipe"])[0], None, 400.0), ("b", encode(["pasta recipe"])[0], None, 300.0),
                ("c", encode(["tax forms"])[0], None, 900.0)]
        self.assertEqual(groups_to_open(pool), [["a", "b"]])


class PipelineTests(unittest.TestCase):

    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.engine = create_engine(f"sqlite:///{Path(self.folder.name) / 'test.db'}")
        initialize_database(self.engine)
        self.sessions = sessionmaker(bind=self.engine)

    def tearDown(self) -> None:
        self.engine.dispose()
        self.folder.cleanup()

    def window(self, application: str, title: str, start: datetime, minutes: float) -> int:
        with self.sessions.begin() as db:
            row = DesktopActivity(platform="darwin", application=application, window_title=title, type="active",
                                  started_at=start, ended_at=start + timedelta(minutes=minutes))
            db.add(row)
            db.flush()
            return row.id

    def session_a(self) -> None:
        self.window("Terminal", "core — python3 ◂ python3 -m backend.server — 120×40", BASE, 15)
        self.window("Code", "main.py — core", BASE + timedelta(minutes=15), 10)
        self.window("Google Chrome", "Pasta Recipe Ideas - YouTube - Google Chrome", BASE + timedelta(minutes=25), 4)
        self.window("desktop", "desktop", BASE + timedelta(minutes=29), 2)
        self.window("Finder", "core", BASE + timedelta(minutes=31), 1)

    def run_at(self, now: datetime, **options) -> dict:
        return pipeline.run(self.sessions, encode, MODEL, now=now, **options)

    def segments(self) -> list[Segment]:
        with self.sessions() as db:
            return list(db.scalars(select(Segment).order_by(Segment.started_at)))

    def test_file_events_are_noise_not_activity(self) -> None:
        from backend.database.main import FileEvent
        self.session_a()
        with self.sessions.begin() as db:
            # The watcher indexing a folder an hour later: no window was used then.
            for n in range(30):
                db.add(FileEvent(type="indexed", path=f"/ders/odev/resim_{n}.png",
                                 occurred_at=BASE + timedelta(hours=1, seconds=n)))
            db.add(FileEvent(type="deleted", path="/ders/old.pdf", occurred_at=BASE + timedelta(minutes=20)))
        before = len(self.segments())
        self.run_at(BASE + timedelta(days=1))
        with self.sessions() as db:
            events = list(db.scalars(select(FileEvent)))
            self.assertTrue(all(e.segment_id is None and e.context_id is None for e in events))
            self.assertEqual({e.assignment_reason for e in events}, {"noise: file event"})
            names = set(db.scalars(select(Context.name)))
        self.assertEqual(names, {"core"})  # no context from the indexed files
        self.assertFalse(any("resim" in (s.title or "") for s in self.segments()))
        self.assertEqual(self.run_at(BASE + timedelta(days=1)), {"changed": False})  # read once
        self.assertGreaterEqual(len(self.segments()), before)

    def test_a_run_builds_segments_and_opens_contexts(self) -> None:
        self.session_a()
        self.window("Terminal", "core — python3 ◂ python3 -m backend.server — 120×40", BASE + timedelta(days=1), 3)
        result = self.run_at(BASE + timedelta(days=2))
        self.assertEqual((result["contextsOpened"], result["noise"]), (1, 2))
        with self.sessions() as db:
            [context] = db.scalars(select(Context))
            self.assertEqual((context.name, context.name_source, context.status), ("core", "anchor", "provisional"))
            rows = list(db.scalars(select(DesktopActivity)))
            # every row ends up in a segment or is marked as noise, so it is not read again
            self.assertTrue(all(row.segment_id or row.assignment_reason.startswith("noise: ") for row in rows))
        core_a, video, core_b = self.segments()
        self.assertEqual((core_a.context_id, core_a.assignment_method, core_a.anchor), (context.id, "new", "folder:core"))
        self.assertEqual((core_b.context_id, core_b.assignment_method), (context.id, "rule"))  # the next day, same folder
        self.assertEqual((video.context_id, video.assignment_reason), (None, "too short to open a context"))
        self.assertEqual({s.status for s in (core_a, video, core_b)}, {"closed"})
        self.assertEqual(self.run_at(BASE + timedelta(days=2)), {"changed": False})

    def test_the_open_session_is_rebuilt_until_it_closes(self) -> None:
        self.window("Terminal", "core — python3 ◂ python3 -m backend.server — 120×40", BASE, 12)
        self.run_at(BASE + timedelta(minutes=14))
        [open_] = self.segments()
        self.assertEqual(open_.status, "active")
        self.window("Code", "main.py — core", BASE + timedelta(minutes=13), 8)
        # quiet for 20 minutes in the database, but a window has been in focus since then
        self.run_at(BASE + timedelta(minutes=41), ongoing=BASE + timedelta(minutes=22))
        [still_open] = self.segments()
        self.assertEqual((still_open.id, still_open.status, still_open.active_seconds), (open_.id, "active", 1200.0))
        self.run_at(BASE + timedelta(hours=2))
        [closed] = self.segments()
        self.assertEqual((closed.id, closed.status), (open_.id, "closed"))
        with self.sessions() as db:
            self.assertEqual(len(list(db.scalars(select(Context)))), 1)  # opened once, not on every run

    def test_a_capture_and_music_join_the_segment_they_happened_in(self) -> None:
        self.session_a()
        with self.sessions.begin() as db:
            resource = BrowserResource(identity_key="k", event_id="e", main_type="item", adapter="youtube",
                                       type="video_watched", occurred_at=BASE, url="https://youtube.com/watch?v=1",
                                       title="YouTube", data={})
            db.add(resource)
            db.flush()
            db.add(BrowserCaptureRecord(id="c1", resource_id=resource.id, occurred_at=BASE + timedelta(minutes=26),
                                        payload_hash="h", data={"data": {"videoTitle": "Pasta Recipe Ideas",
                                                                         "channelName": "Chef"}}))
            db.add(MediaSpanRecord(platform="darwin", application="Spotify", title="Song", artist="Band",
                                   started_at=BASE + timedelta(minutes=2), ended_at=BASE + timedelta(minutes=6)))
        self.run_at(BASE + timedelta(days=1))
        with self.sessions() as db:
            capture = db.get(BrowserCaptureRecord, "c1")
            window = db.scalar(select(DesktopActivity).where(DesktopActivity.application == "Google Chrome"))
            self.assertEqual(capture.segment_id, window.segment_id)
            core = db.scalar(select(Segment).where(Segment.anchor == "folder:core"))
            self.assertEqual(db.scalar(select(MediaSpanRecord)).segment_id, core.id)
        [segment] = queries.list_segments(self.sessions, None, 10)  # the video, unassigned
        self.assertEqual(segment["items"][0]["text"], "Pasta Recipe Ideas — Chef")

    def test_user_edits_are_kept_by_later_runs(self) -> None:
        self.session_a()
        self.run_at(BASE + timedelta(days=1))
        core_a, video = self.segments()
        queries.move_segment(self.sessions, video.id, core_a.context_id)
        moved = queries.move_segment(self.sessions, core_a.id, None)  # a new context of its own
        queries.rename_context(self.sessions, moved["contextId"], "  Thesis   backend ")
        self.window("Terminal", "core — python3 ◂ python3 -m backend.server — 120×40", BASE + timedelta(days=1), 12)
        self.run_at(BASE + timedelta(days=2))
        with self.sessions() as db:
            video = db.get(Segment, video.id)
            self.assertEqual(video.assignment_method, "user")
            thesis = db.get(Context, moved["contextId"])
            self.assertEqual((thesis.name, thesis.name_source, thesis.status), ("Thesis backend", "user", "active"))
            # the old core context lost core_a to the user, so the next day's folder opens or joins by rule
            rows = db.scalars(select(DesktopActivity).where(DesktopActivity.segment_id == video.id))
            self.assertTrue(all(row.assignment_method == "user" for row in rows))
        listing = queries.list_contexts(self.sessions)
        self.assertEqual(listing["unassigned"], {"segments": 0, "seconds": 0})
        first, second = (context["id"] for context in listing["contexts"][:2])
        merged = queries.merge_contexts(self.sessions, first, second)
        queries.confirm_context(self.sessions, second)
        with self.sessions() as db:
            self.assertIsNone(db.get(Context, first))
            self.assertEqual(db.get(Context, second).status, "active")
            self.assertTrue(all(s.context_id == second for s in db.scalars(select(Segment))))
        self.assertGreaterEqual(merged["moved"], 1)
        for invalid in (lambda: queries.rename_context(self.sessions, second, " "),
                        lambda: queries.merge_contexts(self.sessions, second, second),
                        lambda: queries.move_segment(self.sessions, 999, second),
                        lambda: queries.confirm_context(self.sessions, first)):
            with self.assertRaises(queries.EditError):
                invalid()


if __name__ == "__main__":
    unittest.main()


class ReviewTests(PipelineTests):
    """The local model checks similarity decisions and unassigned segments (backend/context/review.py)."""

    def segment(self, title: str, vector: list[float], minutes: float, context_id: int | None, method: str | None,
                start: int) -> int:
        from backend.context.pipeline import to_blob
        begin = BASE + timedelta(hours=start)
        with self.sessions.begin() as db:
            segment = Segment(context_id=context_id, started_at=begin, ended_at=begin + timedelta(minutes=minutes),
                              status="closed", title=title, active_seconds=minutes * 60,
                              centroid=to_blob(np.asarray(vector, dtype=np.float32) / np.linalg.norm(vector)),
                              embedding_model="test", assignment_method=method, decisions=[], unfinished_work=[])
            db.add(segment)
            db.flush()
            db.add(DesktopActivity(platform="darwin", application="Google Chrome", window_title=f"{title} - Google Chrome",
                                   type="active", started_at=begin, ended_at=begin + timedelta(minutes=minutes),
                                   segment_id=segment.id, context_id=context_id,
                                   assignment_status="assigned" if context_id else "unassigned",
                                   assignment_method=method if context_id else None))
            return segment.id

    def test_the_model_removes_moves_confirms_and_is_asked_once(self) -> None:
        from backend.context.comparison import review
        from backend.server.jobs import Job
        with self.sessions.begin() as db:
            db.add(Context(name="core", name_source="anchor", status="provisional"))
        anchor = self.segment("core: main.py", [1, 0, 0], 30, 1, "rule", 0)
        pasta = self.segment("Pasta recipes", [0.75, 0.66, 0], 10, 1, "similarity", 1)  # 0.75 to core
        commits = self.segment("Commits · local-secondbrain", [0.6, 0, 0.8], 3, None, None, 2)  # 0.6 to core
        moved = self.segment("Moved by me", [0, 1, 0], 5, 1, "user", 3)
        asked = []

        def answer(prompt, payload, schema, tokens):
            asked.append(payload["segment"]["titles"][0])
            return schema(context=0 if "Pasta" in asked[-1] else 1, reason="x" * 400)

        result = review.run(self.sessions, "test", Job("review", 1, None, 0), answer, BASE + timedelta(days=1))
        self.assertEqual(asked, ["Pasta recipes", "Commits · local-secondbrain"])  # largest first; never rule or user
        self.assertEqual((result["removed"], result["moved"]), (1, 1))
        with self.sessions() as db:
            self.assertIsNone(db.get(Segment, pasta).context_id)
            self.assertEqual(db.get(Segment, pasta).decisions[-1]["verdict"], "none")
            self.assertEqual(len(db.get(Segment, pasta).decisions[-1]["reason"]), 160)  # cut, not rejected
            self.assertEqual(db.get(Segment, commits).context_id, 1)
            self.assertEqual([row.context_id for row in db.scalars(select(DesktopActivity).order_by(DesktopActivity.id))],
                             [1, None, 1, 1])
            self.assertEqual((db.get(Segment, anchor).decisions, db.get(Segment, moved).decisions), ([], []))
        # The pipeline does not reassign what the model rejected, and nothing is asked twice.
        pipeline.run(self.sessions, encode, "test", now=BASE + timedelta(days=1))
        result = review.run(self.sessions, "test", Job("review", 1, None, 0), answer, BASE + timedelta(days=1))
        self.assertEqual((result["checked"], len(asked)), (0, 2))
        with self.sessions() as db:
            self.assertIsNone(db.get(Segment, pasta).context_id)

    def test_an_unusable_answer_is_recorded_once(self) -> None:
        from backend.context.comparison import review
        from backend.server.jobs import Job
        with self.sessions.begin() as db:
            db.add(Context(name="core", name_source="anchor", status="provisional"))
        self.segment("core: main.py", [1, 0, 0], 30, 1, "rule", 0)
        pasta = self.segment("Pasta recipes", [0.75, 0.66, 0], 10, 1, "similarity", 1)
        broken = Mock(side_effect=ValueError("invalid JSON"))
        review.run(self.sessions, "test", Job("review", 1, None, 0), broken, BASE + timedelta(days=1))
        review.run(self.sessions, "test", Job("review", 1, None, 0), broken, BASE + timedelta(days=1))
        broken.assert_called_once()
        with self.sessions() as db:
            self.assertEqual((db.get(Segment, pasta).context_id, db.get(Segment, pasta).decisions[-1]["verdict"]),
                             (1, "unclear"))


class BatchTests(unittest.TestCase):
    """New rows run the pipeline in batches: a full batch at once, else after the batch deadline."""

    def test_runs_on_a_full_batch_or_after_the_deadline(self) -> None:
        import threading
        import time
        from unittest.mock import patch
        from backend.context.job import ContextJob

        runs: list[float] = []
        ran = threading.Event()

        def fake_run(*args, **kwargs):
            runs.append(time.monotonic())
            ran.set()
            return {"changed": False}

        with patch("backend.context.job.pipeline.run", side_effect=fake_run):
            job = ContextJob(Mock(), lambda texts: [], "test", interval=60, batch_size=3, batch_seconds=0.4)
            job.start()
            self.addCleanup(job.stop)
            self.assertTrue(ran.wait(2))  # the first run at start
            ran.clear()
            job.trigger(); job.trigger()
            self.assertFalse(ran.wait(0.15))  # two rows: not a batch yet
            job.trigger()
            self.assertTrue(ran.wait(0.2))    # the third fills the batch
            ran.clear()
            started = time.monotonic()
            job.trigger()
            self.assertTrue(ran.wait(2))      # one row: run at the deadline
            self.assertGreaterEqual(runs[-1] - started, 0.35)
            self.assertEqual(len(runs), 3)
