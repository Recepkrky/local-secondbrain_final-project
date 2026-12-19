"""Scored assignments and incremental review on isolated databases."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import numpy as np
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.context import pipeline, queries, review
from backend.context.flow import Candidate, match, rank, unit
from backend.context.items import describe_window
from backend.context.job import ContextJob
from backend.database.main import (BrowserCaptureRecord, BrowserResource, Context, DesktopActivity,
                                   Description, Evidence, MediaSpanRecord, Segment, initialize_database)
from backend.server.jobs import Job

BASE = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


def encode(texts):
    return [[0, 1] if "passport" in t.lower() else [1, 0] for t in texts]


def job():
    return Job("review", 1, None, 0)


class DatabaseTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.engine = create_engine(f"sqlite:///{self.root / 'test.db'}")
        self.addCleanup(self.engine.dispose)
        initialize_database(self.engine)
        self.sessions = sessionmaker(bind=self.engine)

    def window(self, title, start, seconds=1, kind="active", app="Code"):
        with self.sessions.begin() as db:
            row = DesktopActivity(application=app, window_title=title, type=kind,
                                  started_at=BASE + timedelta(seconds=start),
                                  ended_at=BASE + timedelta(seconds=start+seconds))
            db.add(row)
            db.flush()
            return row.id

    def batch(self, encoder=encode, limit=32):
        return pipeline.run(self.sessions, encoder, "test", now=BASE + timedelta(minutes=10), limit=limit)

    def rows(self, cls):
        with self.sessions() as db:
            return list(db.scalars(select(cls).order_by(*cls.__table__.primary_key)))


class PipelineTests(DatabaseTest):
    def test_manual_classification_skips_resumed_segment_across_batches(self):
        runner = ContextJob(self.sessions, encode, "test", max_batch=1)
        self.window("Core vector search", 0, 600)
        self.assertFalse(runner.run_now(job())["changed"])
        self.window("Send passport confirmation", 601, app="Mail")
        self.window("Core vector search", 603)
        result = runner.run_now(job())
        self.assertTrue(result["deferredLatest"])
        self.assertEqual(result["segments"], 1)
        core, mail = self.rows(Segment)
        self.assertIsNone(core.assigned_at)
        self.assertIsNotNone(mail.assigned_at)
        self.assertFalse(runner.run_now(job())["changed"])
        self.assertTrue(review.run(self.sessions, "test", job(), now=BASE + timedelta(minutes=12))["deferredLatest"])
        self.assertEqual(review.run(self.sessions, "test", job(), now=BASE + timedelta(hours=1))["assigned"], 1)

    def test_only_bare_desktop_focus_is_removed_before_embedding(self):
        empty = self.window("desktop", 0, 45, app="Desktop")
        with self.sessions.begin() as db:
            db.get(DesktopActivity, empty).data = {
                "kind": "focus_span", "app_id": "desktop", "document_path": None, "end_reason": "no_focus"}
        encoder = Mock(side_effect=encode)
        self.assertEqual(self.batch(encoder)["noise"], 1)
        encoder.assert_not_called()
        self.assertFalse(self.rows(Segment))
        self.assertEqual(self.batch()["count"], 0)
        self.assertEqual(self.rows(DesktopActivity)[0].assignment_reason, "noise: empty desktop focus")

        for i, payload in enumerate([{"document_path": "/work/report"}, {"text": "important"}]):
            key = self.window("desktop", 50+i, app="Desktop")
            with self.sessions.begin() as db:
                db.get(DesktopActivity, key).data = payload
        self.window("desktop", 53, kind="click", app="Desktop")
        self.window("desktop", 55, app="Code")
        self.window("Select File", 57, app="Desktop")
        self.window("Passport renewal", 59, app="Mail")
        self.assertEqual(self.batch()["noise"], 0)
        self.assertTrue(all(row.segment_id for row in self.rows(DesktopActivity)[1:]))

    def test_content_keywords_are_embedded_and_cached(self):
        key = self.window("Untitled", 0)
        with self.sessions.begin() as db:
            db.get(DesktopActivity, key).data = {"content": "FAISS embeddings similarity vector search"}
        encoder = Mock(side_effect=encode)
        self.batch(encoder)
        self.assertIn("Keywords:", encoder.call_args.args[0][0])
        self.assertIn("faiss", encoder.call_args.args[0][0])
        listed = queries.list_segments(self.sessions, None, 10)
        self.assertIn("Keywords:", listed[0]["items"][0]["text"])
        key = self.window("Untitled", 2)
        with self.sessions.begin() as db:
            db.get(DesktopActivity, key).data = {"content": "FAISS embeddings similarity vector search"}
        encoder.reset_mock()
        self.batch(encoder)
        encoder.assert_not_called()

    def test_browser_capture_replaces_matching_window_in_batch(self):
        from backend.context.items import Rows, build_items
        rows = Rows(
            desktop=[dict(id=1, application="Google Chrome", window_title="Passport renewal - Gmail - Google Chrome",
                          type="active", started_at=BASE, ended_at=BASE + timedelta(seconds=30), data={})],
            captures=[dict(id=2, adapter="gmail", type="email_viewed", title="Passport renewal",
                           occurred_at=BASE + timedelta(seconds=10), data={"data": {"subject": "Passport renewal",
                           "body": "Please renew the passport"}})])
        result = build_items(rows)
        self.assertEqual(len(result.items), 1)
        self.assertEqual(result.items[0].source, "browser")
        self.assertEqual(result.items[0].seconds, 30)
        self.assertEqual(len(result.items[0].refs), 2)

    def test_processing_copies_and_short_actions(self):
        self.assertEqual(describe_window("Terminal", "core — ✳ fix tests — 120×40")[0], "core: fix tests")
        title = "(3) Send passport - Gmail - Google Chrome"
        self.window(title, 1, app="Google Chrome")
        self.window("status report", 2, app="Finder")
        self.window("New Tab", 3, app="Firefox")
        self.window("unchanged", 4, kind="collector.heartbeat")
        self.window("resting", 5, kind="idle")
        self.assertEqual(self.batch()["noise"], 2)
        self.assertEqual(self.rows(DesktopActivity)[0].window_title, title)
        self.assertEqual(self.rows(Segment)[0].title, "Send passport")
        self.assertTrue(self.rows(Evidence)[2].weak)
        self.assertEqual(len(queries.list_segments(self.sessions, None, 10)), 3)
        self.assertEqual(self.rows(Context), [])

    def test_count_time_and_rollover_during_encode_and_restart(self):
        clock = [0]
        calls = []
        def slow(texts):
            calls.append(texts)
            self.window("main.py — Core", 2)
            return encode(texts)
        runner = ContextJob(self.sessions, slow, "test", max_batch=2, wait=10, clock=lambda: clock[0])
        self.window("main.py — Core", 0)
        self.assertFalse(runner.batch())
        self.window("main.py — Core", 1)
        self.assertEqual(runner.batch(), 2)
        self.assertIsNone(self.rows(DesktopActivity)[-1].segment_id)
        clock[0] = 10
        self.assertEqual(runner.batch(), 1)
        self.assertEqual(len(calls), 1)
        [observation] = self.rows(Evidence)
        self.assertEqual((observation.seconds, len(observation.refs)), (3, 3))
        self.window("passport pickup", 3)
        with self.assertRaises(RuntimeError):
            self.batch(Mock(side_effect=RuntimeError()))
        self.assertIsNone(self.rows(DesktopActivity)[-1].segment_id)
        self.batch()
        self.assertEqual(len(self.rows(Segment)), 2)
        self.assertEqual(self.batch()["count"], 0)

    def test_tutorial_and_email_and_resume(self):
        self.window("Core: FAISS vector search for local notes", 0, 600)
        with self.sessions.begin() as db:
            r = BrowserResource(identity_key="k", event_id="e", main_type="item", adapter="youtube",
                                type="video_watched", occurred_at=BASE, url="https://youtube.com/watch?v=1",
                                title="Newer unrelated video", data={})
            db.add(r)
            db.flush()
            db.add(BrowserCaptureRecord(id="c1", resource_id=r.id, occurred_at=BASE + timedelta(seconds=601),
                                        payload_hash="h", data={"data": {"videoTitle": "FAISS tutorial"}}))
            db.add(MediaSpanRecord(platform="darwin", application="Spotify", started_at=BASE,
                                   ended_at=BASE + timedelta(minutes=1)))
        self.window("Send passport confirmation", 603, 1, app="Mail")
        self.window("Core: FAISS vector search for local notes", 604)
        while self.batch(limit=1)["count"]:
            pass
        first, mail, back = self.rows(DesktopActivity)
        self.assertEqual(first.segment_id, self.rows(BrowserCaptureRecord)[0].segment_id)
        self.assertEqual(first.segment_id, self.rows(MediaSpanRecord)[0].segment_id)
        self.assertNotEqual(first.segment_id, mail.segment_id)
        self.assertEqual(back.assignment_scores[0]["segment"], first.segment_id)
        self.assertEqual(back.segment_id, first.segment_id)
        core, interruption = self.rows(Segment)
        self.assertEqual((core.active_seconds, interruption.active_seconds), (601, 1))
        self.assertEqual((core.status, interruption.status), ("active", "suspended"))
        self.assertEqual(len(self.rows(Description)), 3)
        self.assertFalse(self.rows(Context))
        generate = Mock(side_effect=AssertionError("No exception"))
        self.assertEqual(review.run(self.sessions, "test", job(), generate)["contextsOpened"], 1)
        self.assertFalse(review.run(self.sessions, "test", job(), generate)["changed"])
        self.assertEqual(queries.list_segments(self.sessions, None, 5)[0]["seconds"], 1)

    def test_local_bge_return_with_interruption(self):
        from backend.embedding.main import MODEL_DIR, load_model
        from backend.tests.evaluate_segments import CORE, VIDEO, MAIL, RETURN
        if not all((MODEL_DIR / name).is_file() for name in ("onnx/model.onnx", "tokenizer.json")):
            self.skipTest("Requires locally installed BGE")
        self.window(CORE, 0, 600)
        self.window(VIDEO, 600, 15, app="Firefox")
        self.window(MAIL, 615, 1, app="Mail")
        self.window(RETURN, 616, 40)
        self.batch(load_model().encode)
        core, video, mail, resumed = self.rows(DesktopActivity)
        self.assertEqual(core.segment_id, video.segment_id)
        self.assertNotEqual(core.segment_id, mail.segment_id)
        self.assertEqual(core.segment_id, resumed.segment_id)
        self.assertEqual([s.active_seconds for s in self.rows(Segment)], [655, 1])

    def test_different_projects_and_a_common_stack_do_not_force_a_merge(self):
        self.window("Core — FAISS retrieval pipeline", 0, 600, app="Terminal")
        self.window("Clinic — FAISS retrieval pipeline", 610, 600, app="Terminal")
        self.batch(lambda _: [[1,0], [.93,.368]])
        self.assertEqual(len(self.rows(Segment)), 2)
        review.run(self.sessions, "test", job(), Mock(return_value=review.Review(changes=[])))
        self.assertEqual(len(self.rows(Context)), 2)

    def test_later_return_reopens_same_id_and_excludes_the_gap(self):
        self.window("main.py — Core", 0, 601)
        self.batch()
        review.run(self.sessions, "test", job(), now=BASE + timedelta(hours=1))
        [before] = self.rows(Segment)
        self.assertEqual(before.status, "closed")
        self.window("Passport", 3601, 2)
        self.window("main.py — Core", 3604, 20)
        pipeline.run(self.sessions, encode, "test", now=BASE + timedelta(seconds=3625))
        after, mail = self.rows(Segment)
        self.assertEqual((after.id, after.active_seconds, after.status), (before.id,621,"active"))
        self.assertEqual(mail.active_seconds, 2)

    def test_edits_and_merges_survive_later_runs(self):
        self.window("main.py — Core", 0, 600)
        self.window("passport", 601, 1)
        self.batch()
        review.run(self.sessions, "test", job())
        first, second = self.rows(Segment)
        moved = queries.move_segment(self.sessions, second.id, None)["contextId"]
        queries.rename_context(self.sessions, moved, "  Thesis   work ")
        queries.confirm_context(self.sessions, moved)
        queries.merge_contexts(self.sessions, first.context_id, moved)
        self.window("passport", 602)
        self.batch()
        review.run(self.sessions, "test", job())
        self.assertTrue(all(r.assignment_method == "user" for r in self.rows(DesktopActivity)))
        self.assertEqual(self.rows(Context)[0].name, "Thesis work")
        with self.assertRaises(queries.EditError):
            queries.merge_contexts(self.sessions, moved, moved)

    def test_exception_review_recomputes_before_classifying(self):
        self.window("Core retrieval", 0, 605)
        self.window("FAISS notes", 606)
        self.batch(lambda _: [[1,0], [.78, .626]])
        first, second = self.rows(Evidence)
        def correct(prompt, items, schema, **kwargs):
            self.assertEqual([it["item"] for it in items], [second.id])
            return review.Review(changes=[review.Correction(item=second.id, target=first.segment_id, reason="Same work")])
        self.assertEqual(review.run(self.sessions, "test", job(), correct)["corrected"], 1)
        [segment] = self.rows(Segment)
        self.assertEqual(segment.active_seconds, 606)
        self.assertGreater(np.frombuffer(segment.centroid, np.float32)[1], .2)
        self.assertTrue(all(row.context_id == segment.context_id for row in self.rows(DesktopActivity)))

    def test_failed_review_keeps_exception_pending_for_retry(self):
        self.window("Core retrieval", 0, 605)
        self.window("FAISS notes", 606)
        self.batch(lambda _: [[1, 0], [.78, .626]])
        unavailable = Mock(side_effect=FileNotFoundError("GGUF unavailable"))
        result = review.run(self.sessions, "test", job(), unavailable)
        self.assertIn("unavailable", result["reviewError"])
        self.assertEqual([e.dirty for e in self.rows(Evidence)], [False, True])
        retry = Mock(return_value=review.Review(changes=[]))
        review.run(self.sessions, "test", job(), retry)
        retry.assert_called_once()
        review.run(self.sessions, "test", job(), retry)
        retry.assert_called_once()
        self.assertFalse(any(e.dirty for e in self.rows(Evidence)))

    def test_coalescing_preserves_item_ids_and_separate_point_actions(self):
        with self.sessions.begin() as db:
            db.add(BrowserResource(id=1, identity_key="k", event_id="last", main_type="item",
                                   adapter="gmail", type="email_send_clicked", occurred_at=BASE,
                                   url="https://mail.example.org/compose", title="Updated subject", data={}))
            db.flush()
            for i, main_type in enumerate(["item", "item", "event", "event"]):
                db.add(BrowserCaptureRecord(id=f"mail{i}", resource_id=1, occurred_at=BASE+timedelta(seconds=i),
                       payload_hash=str(i), data={"mainType":main_type, "title":"Passport", "data":{"subject":"Passport"}}))
        self.batch()
        self.assertEqual([len(e.refs) for e in self.rows(Evidence)], [2,1,1])
        self.assertEqual(len(self.rows(Description)), 1)
        self.assertEqual(self.rows(Segment)[0].active_seconds, 0)
        self.assertEqual(len(self.rows(BrowserCaptureRecord)), 4)

    def test_reject_unoffered_correction_and_user_edit_during_inference(self):
        self.window("Core retrieval", 0)
        self.window("FAISS notes", 2)
        self.batch(lambda _: [[1,0], [.78,.626]])
        def suggest(*args, **kwargs):
            queries.move_segment(self.sessions, 2, None)
            return review.Review(changes=[review.Correction(item=2, target=999, reason="Unknown"),
                                          review.Correction(item=2, target=1, reason="Same")])
        self.assertEqual(review.run(self.sessions, "test", job(), suggest)["corrected"], 0)
        self.assertEqual(self.rows(Segment)[1].assignment_method, "user")


class ScoreTests(unittest.TestCase):
    def test_time_alone_and_one_lucky_item_are_insufficient(self):
        v = np.array([1, 0])
        candidate = Candidate(1, unit([.65, .76]), np.array([v]), set(), 0)
        immediate = rank(v, set(), [candidate], alpha=.9)
        self.assertIsNone(match(immediate))
        candidate.gap = 900
        self.assertLess(rank(v, set(), [candidate])[0]["score"], immediate[0]["score"])
        candidate.centroid = unit([0,1])
        self.assertIsNone(match(rank(v, set(), [candidate])))
        candidates = [Candidate(i, v, np.array([v]), set(), 0) for i in range(1,7)]
        board = rank(v, set(), candidates)
        self.assertEqual(len(board), 5)
        self.assertIsNone(match(board))
        self.assertEqual(match(board[:1]), 1)
