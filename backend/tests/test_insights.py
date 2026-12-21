"""Tests for the proactive 'For you' layer: migration, memory, signals, planner/executor/writer,
validation, web approval, note saving, feedback, and read-only replay CLI."""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from typing import Any

import numpy as np
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.database.main import (
    BrowserCaptureRecord,
    BrowserResource,
    Context,
    DesktopActivity,
    File,
    FileEvent,
    Insight,
    RuntimeState,
    Segment,
    Summary,
    initialize_database,
)
from backend.database.migrations import INSIGHTS_REVISION
from backend.embedding.search import SearchResult
from backend.fileTrack.pipeline import hash_file
from backend.insights import memory, plan, replay, signals, store
from backend.server.main import Output, Server

TZ_PLUS3 = timezone(timedelta(hours=3))


def _vec(*vals: float) -> np.ndarray:
    arr = np.asarray(vals, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    return arr / norm if norm > 0 else arr


def _blob(*vals: float) -> bytes:
    return _vec(*vals).tobytes()


class FakeEmbeddings:
    """Minimal in-memory FAISS-like file vector lookup for resurface tests."""

    def __init__(self, vectors: dict[int, tuple[str, np.ndarray]]) -> None:
        self.records = {str(fid): {"hash": h} for fid, (h, _) in vectors.items()}
        self._vecs = {fid: v for fid, (_, v) in vectors.items()}
        self.file_index = self

    def load_indexes(self) -> None:
        return None

    def reconstruct(self, fid: int) -> np.ndarray:
        return self._vecs[fid]


class InsightsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = self.root / "test.db"
        self.engine = create_engine(f"sqlite:///{self.db_path}")
        initialize_database(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.stream = io.StringIO()
        self.server = Server(Output(self.stream), self.sessions, search_engine=None)
        self.server.notes_folder = self.root / "notes"
        self.server.jobs.resources = lambda: {"optionalAllowed": True}
        self.now = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)
        self.server._now = lambda: self.now

    def tearDown(self) -> None:
        self.server.close()
        self.engine.dispose()
        self.temp.cleanup()

    def messages(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.stream.getvalue().splitlines()]

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        req: dict[str, Any] = {"id": 1, "method": method}
        if params is not None:
            req["params"] = params
        fut = self.server.handle_line(json.dumps(req))
        assert fut is not None
        fut.result(timeout=10)
        return [m for m in self.messages() if "id" in m][-1]

    def _add_context(self, cid: int, name: str) -> None:
        with self.sessions.begin() as db:
            db.add(Context(id=cid, name=name, status="active"))

    def _add_segment(
        self,
        *,
        context_id: int | None,
        started_at: datetime,
        active_seconds: float,
        title: str,
        status: str = "closed",
        centroid: bytes | None = None,
        with_activity: bool = True,
    ) -> int:
        ended_at = started_at + timedelta(seconds=max(active_seconds, 1.0))
        with self.sessions.begin() as db:
            seg = Segment(
                context_id=context_id,
                started_at=started_at,
                ended_at=ended_at,
                status=status,
                title=title,
                active_seconds=active_seconds,
                centroid=centroid,
                embedding_model="test",
            )
            db.add(seg)
            db.flush()
            if with_activity:
                db.add(DesktopActivity(
                    platform="darwin",
                    application="Code",
                    window_title=title,
                    type="active",
                    started_at=started_at,
                    ended_at=ended_at,
                    context_id=context_id,
                    segment_id=seg.id,
                    assignment_status="assigned" if context_id else "unassigned",
                ))
            return seg.id

    def _add_reading_capture(
        self,
        *,
        capture_id: str,
        adapter: str,
        title: str,
        url: str,
        text_field: str,
        text: str,
        occurred_at: datetime,
        segment_id: int | None = None,
        context_id: int | None = None,
        reading_seconds: int | None = None,
    ) -> None:
        inner: dict[str, Any] = {"title": title, "url": url, text_field: text}
        if reading_seconds is not None:
            inner["readingSeconds"] = reading_seconds
        payload = {
            "schemaVersion": 1,
            "id": capture_id,
            "adapter": adapter,
            "type": "paper_viewed" if adapter == "arxiv" else "article_viewed",
            "occurredAt": occurred_at.isoformat(),
            "url": url,
            "title": title,
            "data": inner,
        }
        with self.sessions.begin() as db:
            res = BrowserResource(
                identity_key=f"event:{capture_id}",
                event_id=capture_id,
                main_type="event",
                adapter=adapter,
                type=payload["type"],
                occurred_at=occurred_at,
                url=url,
                title=title,
                data=inner,
            )
            db.add(res)
            db.flush()
            db.add(BrowserCaptureRecord(
                id=capture_id,
                resource_id=res.id,
                occurred_at=occurred_at,
                payload_hash=f"h-{capture_id}",
                data=payload,
                segment_id=segment_id,
                context_id=context_id,
                assignment_status="assigned" if context_id else "unassigned",
            ))

    # --- 1. Migration test ---

    def test_v5_database_migrates_to_v6_and_preserves_rows(self) -> None:
        v5_path = self.root / "v5_only.db"
        eng = create_engine(f"sqlite:///{v5_path}")
        try:
            initialize_database(eng)
            with sessionmaker(eng).begin() as db:
                db.add(Context(id=42, name="Preserved"))
            with eng.begin() as conn:
                conn.exec_driver_sql("DROP TABLE insights")
                conn.exec_driver_sql("DROP TABLE summaries")
                conn.exec_driver_sql("DELETE FROM core_schema_version WHERE revision=?", (INSIGHTS_REVISION,))
            initialize_database(eng)
            with sessionmaker(eng)() as db:
                self.assertEqual(db.get(Context, 42).name, "Preserved")
                self.assertEqual(list(db.scalars(select(Insight))), [])
                self.assertEqual(list(db.scalars(select(Summary))), [])
            with eng.connect() as conn:
                revs = {r for (r,) in conn.exec_driver_sql("SELECT revision FROM core_schema_version")}
                self.assertIn(INSIGHTS_REVISION, revs)
        finally:
            eng.dispose()

    # --- 2. Memory summaries ---

    def test_memory_segment_and_context_summaries_hash_cap_and_budget(self) -> None:
        self._add_context(1, "Core")
        short_id = self._add_segment(
            context_id=1, started_at=self.now - timedelta(hours=8),
            active_seconds=120.0, title="Quick check",
        )
        long1 = self._add_segment(
            context_id=1, started_at=self.now - timedelta(hours=6),
            active_seconds=600.0, title="Implement parser",
        )
        long2 = self._add_segment(
            context_id=1, started_at=self.now - timedelta(hours=4),
            active_seconds=900.0, title="Write tests",
        )

        calls: list[Any] = []

        def fake_gen(prompt: str, payload: dict[str, Any], schema: Any, tokens: int = 256) -> Any:
            calls.append((schema.__name__, payload))
            if schema is memory.SegmentSummaryOut:
                return schema.model_validate({
                    "sentences": [{"text": f"Worked on {payload['segmentTitle']}.", "sources": [1]}]
                })
            return schema.model_validate({
                "sentences": [{"text": "Core progress across segments.", "sources": [1, 2]}]
            })

        # Short segment (< 5 min): deterministic, zero LLM calls.
        res_short = memory.summarize_segment(self.sessions, short_id, generate=fake_gen, allow_optional=lambda: False, now=self.now)
        self.assertEqual((res_short["status"], res_short["mode"]), ("created", "deterministic"))
        self.assertEqual(len(calls), 0)

        # Budget false skips model summary for >= 5 min segment.
        res_budget = memory.summarize_segment(self.sessions, long1, generate=fake_gen, allow_optional=lambda: False, now=self.now)
        self.assertEqual((res_budget["status"], res_budget["reason"]), ("skipped", "budget"))

        # Budget true creates model summary.
        res_long1 = memory.summarize_segment(self.sessions, long1, generate=fake_gen, allow_optional=lambda: True, now=self.now)
        self.assertEqual((res_long1["status"], res_long1["mode"]), ("created", "model"))
        self.assertEqual(len(calls), 1)

        # Same input hash does not re-summarize.
        res_again = memory.summarize_segment(self.sessions, long1, generate=fake_gen, allow_optional=lambda: True, now=self.now)
        self.assertEqual(res_again["status"], "unchanged")
        self.assertEqual(len(calls), 1)

        # Moving/adding a row changes input_hash -> re-summarizes.
        with self.sessions.begin() as db:
            db.add(DesktopActivity(
                platform="darwin", application="Terminal", window_title="pytest run", type="active",
                started_at=self.now - timedelta(hours=6), ended_at=self.now - timedelta(hours=5, minutes=50),
                context_id=1, segment_id=long1, assignment_status="assigned",
            ))
        res_changed = memory.summarize_segment(self.sessions, long1, generate=fake_gen, allow_optional=lambda: True, now=self.now)
        self.assertEqual(res_changed["status"], "updated")
        self.assertEqual(len(calls), 2)

        # Context summary rebuilt from >= 2 segment summaries; not rebuilt again within 3 hours.
        memory.summarize_segment(self.sessions, long2, generate=fake_gen, allow_optional=lambda: True, now=self.now)
        ctx_res = memory.summarize_context(self.sessions, 1, generate=fake_gen, allow_optional=lambda: True, now=self.now)
        self.assertEqual(ctx_res["status"], "created")
        ctx_too_soon = memory.summarize_context(
            self.sessions, 1, generate=fake_gen, allow_optional=lambda: True,
            now=self.now + timedelta(hours=1),
        )
        self.assertEqual((ctx_too_soon["status"], ctx_too_soon["reason"]), ("skipped", "too_recent"))

        # Hourly cap: once 12 model summaries exist in last hour, next model summary is skipped.
        with self.sessions.begin() as db:
            for i in range(100, 112):
                db.add(Summary(
                    scope="segment", ref_id=i, text=f"Summary {i} [1]", sources=[{"number": 1}],
                    input_hash=f"h-{i}", model="gemma-4-e2b", created_at=self.now, updated_at=self.now,
                ))
        long3 = self._add_segment(
            context_id=1, started_at=self.now - timedelta(hours=2),
            active_seconds=600.0, title="Capped segment",
        )
        res_cap = memory.summarize_segment(self.sessions, long3, generate=fake_gen, allow_optional=lambda: True, now=self.now)
        self.assertEqual((res_cap["status"], res_cap["reason"]), ("skipped", "hourly_cap"))

    # --- 3. Signals (positive & negative cases) ---

    def test_signals_returned_long_running_and_resurface_positive_and_negative(self) -> None:
        self._add_context(1, "Alpha")
        self._add_context(2, "Beta")

        # Returned: negative (< 5 days gap) vs positive (>= 5 days gap).
        self._add_segment(context_id=1, started_at=self.now - timedelta(days=2), active_seconds=600, title="Earlier Alpha")
        seg_a2 = self._add_segment(context_id=1, started_at=self.now - timedelta(hours=1), active_seconds=600, title="Latest Alpha")
        with self.sessions() as db:
            self.assertIsNone(signals.detect_returned(db, now=self.now, context_id=1, tz=TZ_PLUS3))

        self._add_segment(context_id=2, started_at=self.now - timedelta(days=9), active_seconds=600, title="Old Beta")
        self._add_segment(context_id=2, started_at=self.now - timedelta(minutes=30), active_seconds=600, title="Back to Beta")
        with self.sessions() as db:
            ret = signals.detect_returned(db, now=self.now, context_id=2, tz=TZ_PLUS3)
            self.assertIsNotNone(ret)
            self.assertEqual(ret["signal"], "returned")
            self.assertIn("9 days", ret["facts"])

        # Long-running: negative (< 3 days) then positive (>= 30 min across 3 days) then quiet after card.
        with self.sessions() as db:
            self.assertIsNone(signals.detect_long_running(db, 1, now=self.now, tz=TZ_PLUS3))
        self._add_segment(context_id=1, started_at=self.now - timedelta(days=5), active_seconds=900, title="Day 1 Alpha")
        with self.sessions() as db:
            lr = signals.detect_long_running(db, 1, now=self.now, tz=TZ_PLUS3)
            self.assertIsNotNone(lr)
            self.assertEqual(lr["signal"], "long_running")
            self.assertIn("3 days", lr["facts"])

        # Adding a card within 3 days suppresses long_running.
        with self.sessions.begin() as db:
            db.add(Insight(
                context_id=1, signal="returned", need="n", why="w", title="Recent",
                body=[{"text": "x", "sources": [1]}], sources=[{"number": 1, "table": "s", "id": 1, "title": "t"}],
                status="new", dedupe_key="recent-1", input_hash="h", created_at=self.now - timedelta(days=1),
                updated_at=self.now - timedelta(days=1),
            ))
        with self.sessions() as db:
            self.assertIsNone(signals.detect_long_running(db, 1, now=self.now, tz=TZ_PLUS3))

        # Resurface: positive (old >= 14d, engagement >= 3m, high similarity) vs negative (recent, low eng, low sim).
        self._add_context(3, "ML Research")
        ctx3_seg = self._add_segment(
            context_id=3, started_at=self.now - timedelta(hours=1),
            active_seconds=600, title="Transformers notes", centroid=_blob(1.0, 0.0),
        )
        old_seg = self._add_segment(
            context_id=None, started_at=self.now - timedelta(days=25),
            active_seconds=600, title="Old ML study", with_activity=False,
        )
        short_old_seg = self._add_segment(
            context_id=None, started_at=self.now - timedelta(days=25),
            active_seconds=60, title="Brief glance", with_activity=False,
        )
        f_good = self.root / "attention_notes.md"
        f_good.write_text("Self attention scales quadratically with sequence length.")
        f_recent = self.root / "recent_notes.md"
        f_recent.write_text("Recent note.")
        f_lowsim = self.root / "pasta.md"
        f_lowsim.write_text("Boil salted water.")
        f_loweng = self.root / "brief.md"
        f_loweng.write_text("Brief file.")

        with self.sessions.begin() as db:
            files = [
                File(id=10, path=str(f_good), hash=hash_file(f_good), index_status="indexed"),
                File(id=11, path=str(f_recent), hash=hash_file(f_recent), index_status="indexed"),
                File(id=12, path=str(f_lowsim), hash=hash_file(f_lowsim), index_status="indexed"),
                File(id=13, path=str(f_loweng), hash=hash_file(f_loweng), index_status="indexed"),
            ]
            db.add_all(files)
            db.flush()
            db.add_all([
                FileEvent(file_id=10, type="indexed", path=str(f_good), occurred_at=self.now - timedelta(days=25), segment_id=old_seg),
                FileEvent(file_id=11, type="indexed", path=str(f_recent), occurred_at=self.now - timedelta(days=3), segment_id=ctx3_seg),
                FileEvent(file_id=12, type="indexed", path=str(f_lowsim), occurred_at=self.now - timedelta(days=25), segment_id=old_seg),
                FileEvent(file_id=13, type="indexed", path=str(f_loweng), occurred_at=self.now - timedelta(days=25), segment_id=short_old_seg),
            ])

        self._add_reading_capture(
            capture_id="cap-arxiv-old", adapter="arxiv", title="Attention Is All You Need",
            url="https://arxiv.org/abs/1706.03762", text_field="abstract",
            text="We propose a new simple network architecture, the Transformer.",
            occurred_at=self.now - timedelta(days=30), reading_seconds=420,
        )
        self._add_reading_capture(
            capture_id="cap-arxiv-lowsim", adapter="arxiv", title="Sourdough Baking",
            url="https://arxiv.org/abs/0000.00000", text_field="abstract",
            text="Fermentation of flour and water.",
            occurred_at=self.now - timedelta(days=30), reading_seconds=420,
        )

        fake_emb = FakeEmbeddings({
            10: (hash_file(f_good), _vec(0.95, 0.31)),
            11: (hash_file(f_recent), _vec(0.99, 0.05)),
            12: (hash_file(f_lowsim), _vec(0.10, 0.99)),
            13: (hash_file(f_loweng), _vec(0.99, 0.05)),
        })
        title_cache = signals.TitleEmbeddingCache(
            lambda texts: [_vec(0.92, 0.39) if "Attention" in t else _vec(0.0, 1.0) for t in texts]
        )

        with self.sessions() as db:
            res = signals.detect_resurface(
                db, 3, now=self.now, embeddings=fake_emb, title_cache=title_cache, threshold=0.70,
            )
            self.assertIsNotNone(res)
            self.assertEqual(res["signal"], "resurface")
            ids = {(c["table"], c["id"]) for c in res["candidates"]}
            self.assertEqual(ids, {("files", 10), ("browser_captures", "cap-arxiv-old")})
            self.assertNotIn(("files", 11), ids)  # too recent
            self.assertNotIn(("files", 12), ids)  # low similarity
            self.assertNotIn(("files", 13), ids)  # < 3 min engagement

    # --- 4. Validation, failure recording, changed-input retry, and clipping ---

    def test_validation_drops_bad_sources_records_failure_once_retries_on_change_and_clips(self) -> None:
        self._add_context(1, "Core")
        self._add_segment(context_id=1, started_at=self.now - timedelta(days=8), active_seconds=600, title="Old Core")
        self._add_segment(context_id=1, started_at=self.now - timedelta(minutes=20), active_seconds=600, title="New Core")
        with self.sessions() as db:
            sig = signals.detect_returned(db, now=self.now, context_id=1, tz=TZ_PLUS3)
            assert sig is not None

        # First run: writer returns only out-of-range sources -> all sentences dropped -> recorded once.
        calls = 0

        def bad_writer(prompt: str, payload: dict[str, Any], schema: Any, tokens: int = 256) -> Any:
            nonlocal calls
            calls += 1
            if schema is plan.PlannerOut:
                return schema.model_validate({"skip": False, "need": "Recap Core", "why": "Away", "actions": []})
            return schema.model_validate({
                "title": "T" * 180,  # clipped to 120 in mode="before"
                "body": [
                    {"text": "Bad citation only.", "sources": [99]},
                    {"text": "No citations at all.", "sources": []},
                ],
            })

        r1 = plan.generate_insight_for_signal(
            self.sessions, sig, [sig], now=self.now, tz=TZ_PLUS3, generate=bad_writer, allow_optional=lambda: True,
        )
        self.assertEqual((r1["status"], r1["stage"]), ("failed", "writer"))
        self.assertEqual(calls, 2)

        # Same input must NOT retry.
        r2 = plan.generate_insight_for_signal(
            self.sessions, sig, [sig], now=self.now, tz=TZ_PLUS3, generate=bad_writer, allow_optional=lambda: True,
        )
        self.assertEqual((r2["status"], r2["reason"]), ("skipped", "previously_failed"))
        self.assertEqual(calls, 2)

        # Changed input (e.g. a new segment summary) DOES retry; also test partial drop + clipping.
        self._add_segment(context_id=1, started_at=self.now - timedelta(minutes=5), active_seconds=600, title="Fresh segment")

        def partial_writer(prompt: str, payload: dict[str, Any], schema: Any, tokens: int = 256) -> Any:
            nonlocal calls
            calls += 1
            if schema is plan.PlannerOut:
                return schema.model_validate({
                    "skip": False,
                    "need": "N" * 260,   # clipped to 200
                    "why": "W" * 350,    # clipped to 300
                    "actions": [{"tool": "timeline"}, {"tool": "timeline"}, {"tool": "timeline"}],  # clipped to 2
                })
            return schema.model_validate({
                "title": "X" * 160,  # clipped to 120
                "body": [
                    # keeps [1] (shares its title), drops 999, clips to 400
                    {"text": payload["sources"][0]["title"] + " " + "S" * 500, "sources": [1, 999]},
                    {"text": "Unsourced dropped.", "sources": [888]},  # dropped
                ],
            })

        # A key that failed waits RETRY_AFTER before an automatic retry, even with a new input.
        r_wait = plan.generate_insight_for_signal(
            self.sessions, sig, [sig], now=self.now, tz=TZ_PLUS3, generate=partial_writer, allow_optional=lambda: True,
        )
        self.assertEqual((r_wait["status"], r_wait["reason"]), ("skipped", "recently_failed"))
        r3 = plan.generate_insight_for_signal(
            self.sessions, sig, [sig], now=self.now + plan.RETRY_AFTER, tz=TZ_PLUS3, generate=partial_writer,
            allow_optional=lambda: True,
        )
        self.assertEqual(r3["status"], "created")
        self.assertEqual(len(r3["insight"]["title"]), 120)
        self.assertEqual(len(r3["insight"]["need"]), 200)
        self.assertEqual(len(r3["insight"]["body"]), 1)
        self.assertEqual(len(r3["insight"]["body"][0]["text"]), 400)
        self.assertEqual(r3["insight"]["body"][0]["sources"], [1])
        self.assertEqual(r3["drops"], {"dropped_sources": 2, "dropped_sentences": 1})

        # Inline numeric bracket citations are stripped from prose so remapped chips stay accurate.
        cleaned, _ = store.validate_sentences(
            [{"text": "Reviewed team_onboarding.docx [7] and notes [1, 2].", "sources": [1]}], 3,
        )
        self.assertEqual(cleaned[0]["text"], "Reviewed team_onboarding.docx and notes.")
        self.assertEqual(cleaned[0]["sources"], [1])

    # --- 5. Executor limits + planner limits, cooldown, mute, budget, settings, recording-only ---

    def test_review_fixes_citations_overlap_question_need_and_attempt_cap(self) -> None:
        # "(source 1)" forms are stripped like "[1]".
        self.assertEqual(store._strip_inline_citations("Indexing with BGE (source 1). Done (sources 4, 5)."),
                         "Indexing with BGE. Done.")
        self.assertEqual(store._strip_inline_citations("Browser extensions (source 2), (source 3), (source 4)."),
                         "Browser extensions.")
        # A citation to an unrelated source is dropped; a sentence left without one is dropped.
        sources = [{"number": 1, "title": "TU Munchen computer engineering master"},
                   {"number": 2, "title": "kisisel-bellek session", "excerpt": "Indexing pipeline batches"}]
        drops: dict[str, int] = {}
        kept = plan._supported([{"text": "Spent 110 minutes on kisisel-bellek.", "sources": [1, 2]},
                                {"text": "Applied for the master programme.", "sources": [2]}], sources, drops)
        self.assertEqual(kept, [{"text": "Spent 110 minutes on kisisel-bellek.", "sources": [2]}])
        self.assertEqual(drops, {"dropped_sources": 2, "dropped_sentences": 1})

        self._add_context(1, "Core")
        self._add_segment(context_id=1, started_at=self.now - timedelta(days=7), active_seconds=600, title="Old")
        self._add_segment(context_id=1, started_at=self.now - timedelta(minutes=10), active_seconds=600, title="Now")
        with self.sessions() as db:
            sig = signals.detect_returned(db, now=self.now, context_id=1, tz=TZ_PLUS3)
        calls = 0

        def asks(prompt: str, payload: dict[str, Any], schema: Any, tokens: int = 256) -> Any:
            nonlocal calls
            calls += 1
            return schema.model_validate({"skip": False, "need": "What would you like to do next?", "why": "",
                                          "actions": []})

        # A need that asks the user is a skip, recorded so it is not retried at once.
        first = plan.generate_insight_for_signal(self.sessions, sig, [sig], now=self.now, tz=TZ_PLUS3,
                                                 generate=asks, allow_optional=lambda: True)
        self.assertEqual((first["status"], first["reason"]), ("skipped", "planner_skipped"))
        # Attempts are capped per hour: three more keys fail, the fifth key is not tried.
        for n in range(3):
            other = {**sig, "contextId": 1, "signal": f"returned{n}", "dedupeKey": f"returned:1:extra{n}"}
            plan.generate_insight_for_signal(self.sessions, other, [other], now=self.now, tz=TZ_PLUS3,
                                             generate=asks, allow_optional=lambda: True)
        self.assertEqual(calls, 4)
        fifth = {**sig, "signal": "returned9", "dedupeKey": "returned:1:extra9"}
        capped = plan.generate_insight_for_signal(self.sessions, fifth, [fifth], now=self.now, tz=TZ_PLUS3,
                                                  generate=asks, allow_optional=lambda: True)
        self.assertEqual((capped["status"], capped["reason"]), ("skipped", "attempt_limit"))
        self.assertEqual(calls, 4)

    def test_executor_limits_and_planner_guards(self) -> None:
        self._add_context(1, "Core")
        self._add_segment(context_id=1, started_at=self.now - timedelta(days=7), active_seconds=600, title="Old")
        self._add_segment(context_id=1, started_at=self.now - timedelta(minutes=10), active_seconds=600, title="Now")

        # Executor enforces max 2 actions, max 3 hits per tool, max 400 chars per passage.
        fake_hits = [
            SearchResult(0.9, i, i, 0, f"/tmp/f{i}.md", "A" * 900, None, None)
            for i in range(1, 6)
        ]
        actions = [
            plan.PlannedAction(tool="search_local", query="test"),
            plan.PlannedAction(tool="timeline"),
            plan.PlannedAction(tool="search_local", query="ignored third"),
        ]
        with self.sessions() as db:
            exec_res = plan.execute_actions(
                db, actions, context_id=1, candidates=[], now=self.now, web_allowed=False,
                search_fn=lambda q, k: fake_hits, tz=TZ_PLUS3,
            )
        self.assertEqual(len(exec_res["executed"]), 2)
        search_results = [r for r in exec_res["results"] if r["tool"] == "search_local"]
        self.assertEqual(len(search_results), 3)
        self.assertTrue(all(len(r["excerpt"]) <= 400 for r in search_results))

        with self.sessions() as db:
            sig = signals.detect_returned(db, now=self.now, context_id=1, tz=TZ_PLUS3)
            assert sig is not None

        # Recording-only check on Server.queue_insights_auto.
        self.server.recording = False
        self.assertIsNone(self.server.queue_insights_auto())

        # Settings auto=False stops automatic generation.
        self.call("insights.settings.set", {"auto": False})
        r_off = plan.generate_insight_for_signal(
            self.sessions, sig, [sig], now=self.now, tz=TZ_PLUS3, generate=replay.fake_generate, allow_optional=lambda: True,
        )
        self.assertEqual((r_off["status"], r_off["reason"]), ("skipped", "auto_disabled"))

        # Budget false stops automatic generation.
        self.call("insights.settings.set", {"auto": True})
        r_bud = plan.generate_insight_for_signal(
            self.sessions, sig, [sig], now=self.now, tz=TZ_PLUS3, generate=replay.fake_generate, allow_optional=lambda: False,
        )
        self.assertEqual((r_bud["status"], r_bud["reason"]), ("skipped", "budget"))

        # Create one card, then verify 24h cooldown blocks same (context, signal) even with new dedupeKey.
        r_ok = plan.generate_insight_for_signal(
            self.sessions, sig, [sig], now=self.now, tz=TZ_PLUS3, generate=replay.fake_generate, allow_optional=lambda: True,
        )
        self.assertEqual(r_ok["status"], "created")
        sig_next = {**sig, "dedupeKey": "returned:1:next-hour"}
        r_cool = plan.generate_insight_for_signal(
            self.sessions, sig_next, [sig_next], now=self.now + timedelta(hours=2),
            tz=TZ_PLUS3, generate=replay.fake_generate, allow_optional=lambda: True,
        )
        self.assertEqual((r_cool["status"], r_cool["reason"]), ("skipped", "cooldown"))

        # Hourly cap (3/hour) blocks 4th card across other contexts.
        for cid in (2, 3, 4):
            self._add_context(cid, f"C{cid}")
            self._add_segment(context_id=cid, started_at=self.now - timedelta(days=8), active_seconds=600, title=f"Old {cid}")
            self._add_segment(context_id=cid, started_at=self.now - timedelta(minutes=5), active_seconds=600, title=f"New {cid}")
            with self.sessions() as db:
                s = signals.detect_returned(db, now=self.now, context_id=cid, tz=TZ_PLUS3)
                assert s is not None
            res = plan.generate_insight_for_signal(
                self.sessions, s, [s], now=self.now + timedelta(minutes=cid),
                tz=TZ_PLUS3, generate=replay.fake_generate, allow_optional=lambda: True,
            )
            if cid in (2, 3):
                self.assertEqual(res["status"], "created")
            else:
                self.assertEqual((res["status"], res["reason"]), ("skipped", "hourly_limit"))

        # Mute via RPC blocks future generation for that (context, signal) even after cooldown.
        first_id = r_ok["insight"]["id"]
        fb = self.call("insights.feedback", {"id": first_id, "value": "mute"})["result"]
        self.assertTrue(fb["muted"])
        sig_later = {**sig, "dedupeKey": "returned:1:next-week"}
        r_muted = plan.generate_insight_for_signal(
            self.sessions, sig_later, [sig_later], now=self.now + timedelta(days=3),
            tz=TZ_PLUS3, generate=replay.fake_generate, allow_optional=lambda: True,
        )
        self.assertEqual((r_muted["status"], r_muted["reason"]), ("skipped", "muted"))

    # --- 6. Web search never automatic, approval flow, web off ---

    def test_web_search_never_automatic_requires_approval_and_hidden_when_off(self) -> None:
        self._add_context(1, "Rust Async")
        self._add_segment(context_id=1, started_at=self.now - timedelta(days=10), active_seconds=600, title="Tokio start")
        self._add_segment(context_id=1, started_at=self.now - timedelta(minutes=10), active_seconds=600, title="Tokio deadlock")

        # Default: web is OFF.
        self.assertEqual(self.call("insights.settings.get")["result"], {"auto": True, "web": False})

        seen_tools_offered: list[list[str]] = []
        web_called = 0

        def planner_wants_web(prompt: str, payload: dict[str, Any], schema: Any, tokens: int = 256) -> Any:
            if schema is plan.PlannerOut:
                seen_tools_offered.append(list(payload["availableTools"]))
                return schema.model_validate({
                    "skip": False,
                    "need": "Reading on Tokio async mutex deadlocks",
                    "why": "Back to Rust Async after 10 days",
                    "actions": [{"tool": "search_web", "query": "tokio async mutex deadlock best practices"}],
                })
            # Writer: cite the web source (source #1 after deduplication).
            return schema.model_validate({
                "title": "Tokio async mutex guidance",
                "body": [{"text": f"{(payload.get('sources') or [{'title': 'Rust'}])[0]['title']}: avoid holding std::sync::Mutex across await points.",
                          "sources": [1]}],
            })

        def fake_web(query: str) -> list[dict[str, Any]]:
            nonlocal web_called
            web_called += 1
            return [{
                "url": "https://tokio.rs/tokio/tutorial/shared-state",
                "title": "Shared State | Tokio",
                "content": "Do not hold a synchronous mutex across an .await point.",
            }]

        self.server._insights_generate = planner_wants_web
        self.server._insights_web = fake_web
        self.server._insights_web_provider = lambda: "search.local"

        # With web OFF, search_web is NOT offered and NOT executed; card is written locally without web.
        res_off = self.call("insights.refresh", {"contextId": 1})["result"]
        self.assertNotIn("search_web", seen_tools_offered[-1])
        self.assertEqual(web_called, 0)
        self.assertEqual(res_off["status"], "created")

        # Enable web, trigger on a second context -> stores needs_approval WITHOUT calling fake_web.
        self.call("insights.settings.set", {"web": True})
        self._add_context(2, "SQLite WAL")
        self._add_segment(context_id=2, started_at=self.now - timedelta(days=9), active_seconds=600, title="WAL locks")
        self._add_segment(context_id=2, started_at=self.now - timedelta(minutes=5), active_seconds=600, title="WAL retry")
        res_need = self.call("insights.refresh", {"contextId": 2})["result"]
        self.assertIn("search_web", seen_tools_offered[-1])
        self.assertEqual(res_need["status"], "needs_approval")
        self.assertEqual(web_called, 0)  # NEVER runs automatically!
        card_id = res_need["insight"]["id"]
        self.assertEqual(res_need["insight"]["webQuery"], "tokio async mutex deadlock best practices")
        self.assertEqual(res_need["insight"]["webProvider"], "search.local")

        # Turning web OFF hides needs_approval cards from insights.list and rejects approve_web.
        self.call("insights.settings.set", {"web": False})
        listed_off = self.call("insights.list")["result"]["insights"]
        self.assertFalse(any(i["id"] == card_id for i in listed_off))
        err_off = self.call("insights.approve_web", {"id": card_id})
        self.assertEqual(err_off["error"]["code"], "invalid_params")

        # Turning web ON and approving runs fake_web once and completes the card with web citation.
        self.call("insights.settings.set", {"web": True})
        approved = self.call("insights.approve_web", {"id": card_id})["result"]["insight"]
        self.assertEqual(web_called, 1)
        self.assertEqual(approved["status"], "new")
        self.assertEqual(approved["title"], "Tokio async mutex guidance")
        self.assertTrue(any(s.get("url") == "https://tokio.rs/tokio/tutorial/shared-state" for s in approved["sources"]))

    # --- 7. Save as note via notes.py + feedback fed to planner + stats ---

    def test_save_as_note_feedback_given_to_planner_and_stats(self) -> None:
        self._add_context(1, "Thesis")
        self._add_segment(context_id=1, started_at=self.now - timedelta(days=8), active_seconds=600, title="Draft ch1")
        self._add_segment(context_id=1, started_at=self.now - timedelta(minutes=5), active_seconds=600, title="Draft ch2")

        planner_payloads: list[dict[str, Any]] = []

        def recording_gen(prompt: str, payload: dict[str, Any], schema: Any, tokens: int = 256) -> Any:
            if schema is plan.PlannerOut:
                planner_payloads.append(payload)
            return replay.fake_generate(prompt, payload, schema, tokens=tokens)

        self.server._insights_generate = recording_gen
        created = self.call("insights.refresh", {"contextId": 1})["result"]["insight"]
        cid = created["id"]

        # Save as note writes <title>.note.md through backend/server/notes.py.
        saved = self.call("insights.save", {"id": cid})["result"]
        self.assertEqual(saved["insight"]["status"], "saved")
        note_id = saved["insight"]["noteId"]
        self.assertTrue(note_id.endswith(".note.md"))
        note_path = self.server.notes_folder / note_id
        self.assertTrue(note_path.is_file())
        content = note_path.read_text(encoding="utf-8")
        self.assertIn("## Sources", content)
        self.assertIn("[1]", content)

        # Mark feedback useful and verify planner receives it on the next planning call.
        self.call("insights.feedback", {"id": cid, "value": "useful"})
        self._add_context(2, "Side Project")
        self._add_segment(context_id=2, started_at=self.now - timedelta(days=7), active_seconds=600, title="SP 1")
        self._add_segment(context_id=2, started_at=self.now - timedelta(minutes=5), active_seconds=600, title="SP 2")
        created2 = self.call("insights.refresh", {"contextId": 2})["result"]["insight"]
        self.assertIn(created["title"], planner_payloads[-1]["userFeedback"]["useful"])

        # Mark second card not_useful: immediately dismissed, hidden from active/all lists,
        # recorded in stats, and never recreated even on a later run with a different dedupe_key.
        fb2 = self.call("insights.feedback", {"id": created2["id"], "value": "not_useful"})["result"]
        self.assertEqual(fb2["insight"]["status"], "dismissed")
        active_ids = [
            i["id"]
            for i in self.call("insights.list", {"status": ["new", "seen", "needs_approval", "saved"]})["result"]["insights"]
        ]
        self.assertNotIn(created2["id"], active_ids)

        # Attempting to generate the same card title again for context 2 is blocked.
        with self.sessions() as db:
            sig2 = signals.detect_returned(db, now=self.now, context_id=2, tz=TZ_PLUS3)
            assert sig2 is not None
        sig2_later = {**sig2, "dedupeKey": "returned:2:later-day"}
        retry_res = plan.generate_insight_for_signal(
            self.sessions, sig2_later, [sig2_later], now=self.now + timedelta(days=2),
            tz=TZ_PLUS3, generate=recording_gen, allow_optional=lambda: True,
        )
        self.assertEqual((retry_res["status"], retry_res["reason"]), ("skipped", "rejected_before"))

        stats = self.call("insights.stats")["result"]
        self.assertEqual(stats["total"], 2)
        self.assertEqual(stats["byFeedback"]["useful"], 1)
        self.assertEqual(stats["byFeedback"]["not_useful"], 1)
        self.assertEqual(stats["byStatus"]["saved"], 1)
        self.assertEqual(stats["byStatus"]["dismissed"], 1)
        self.assertIn("returned", stats["bySignal"])

    # --- 8. Replay CLI read-only + CSV output ---

    def test_replay_cli_is_readonly_and_writes_labelling_csv(self) -> None:
        self._add_context(1, "Core")
        self._add_segment(context_id=1, started_at=datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc), active_seconds=600, title="Old Core")
        self._add_segment(context_id=1, started_at=datetime(2026, 12, 19, 9, 0, tzinfo=timezone.utc), active_seconds=600, title="Returned Core")

        before_bytes = self.db_path.read_bytes()
        csv_path = self.root / "out.csv"
        result = replay.run_replay(
            day="2026-12-19",
            out_csv=csv_path,
            database_path=self.db_path,
            index_dir=self.root / "no-index",
            fake=True,
            tz=TZ_PLUS3,
            verbose=False,
        )
        self.assertEqual(result["cardCounts"].get("returned"), 1)
        self.assertEqual(self.db_path.read_bytes(), before_bytes)  # original DB untouched!
        with csv_path.open("r", encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 1)
        self.assertEqual(list(rows[0].keys()), replay.CSV_COLUMNS)
        self.assertEqual(rows[0]["signal"], "returned")
        self.assertEqual(rows[0]["useful"], "")
        self.assertEqual(rows[0]["comment"], "")


if __name__ == "__main__":
    unittest.main()
