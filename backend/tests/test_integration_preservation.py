from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
from sqlalchemy import select
from backend.tests.test_file_linking import DatabaseTest
from backend.database.main import DesktopActivity, Context, Segment, RuntimeState
from backend.context import pipeline, queries
from backend.context.items import Rows, build_items
from backend.context.keywords import enrich

BASE = datetime(2026,12,1,9,tzinfo=timezone.utc)
def encode(texts):
    return [[0.,1.] if "passport" in text.lower() else [1.,0.] for text in texts]

class PreservationTests(DatabaseTest):
    def window(self,title,start,seconds,body=""):
        with self.sessions.begin() as db:
            row=DesktopActivity(application="Code",window_title=title,type="active",
                started_at=BASE+timedelta(seconds=start),ended_at=BASE+timedelta(seconds=start+seconds),
                data={"content":body} if body else {})
            db.add(row)

    def test_batches_segment_without_assigning_contexts_and_manual_skips_latest(self):
        self.window("Core work",0,700)
        self.window("passport renewal",800,40)
        pipeline.run(self.sessions,encode,"test",now=BASE+timedelta(hours=2))
        self.assertTrue(self.rows(Segment))
        self.assertEqual(self.rows(Context),[])
        from backend.context import review
        from backend.server.jobs import Job
        create = review.Choice.model_validate(dict(action="new", name="Core development", reason="Building Core", continuation="Ongoing software development"))
        review.run(self.sessions, "test", Job("review", 1, None, 0), Mock(return_value=create),
                   defer_latest=True, encode=encode)
        self.assertEqual(len(self.rows(Context)),1)
        segments=self.rows(Segment)
        self.assertIsNotNone(segments[0].context_id)
        self.assertIsNone(segments[-1].context_id)

    def test_keywords_reach_bge_and_are_visible_without_mutating_cache_on_read(self):
        self.window("Untitled",0,180,"FAISS embeddings vectors vectors nearest neighbors")
        encoder=Mock(side_effect=encode)
        pipeline.run(self.sessions,encoder,"test",now=BASE+timedelta(hours=2))
        self.assertIn("Keywords:",encoder.call_args.args[0][0])
        with self.sessions() as db:
            before=db.get(RuntimeState,"keywords:v1:corpus").value
        items=queries.list_segments(self.sessions,None,10)[0]["items"]
        self.assertIn("Keywords:",items[0]["text"])
        with self.sessions() as db:
            self.assertEqual(db.get(RuntimeState,"keywords:v1:corpus").value,before)

    def test_browser_content_keywords_survive_window_deduplication(self):
        rows = Rows(desktop=[dict(id=1,application="Google Chrome",
            window_title="Flight tickets - Gmail - Google Chrome",type="active",
            started_at=BASE,ended_at=BASE+timedelta(seconds=180))],
            captures=[dict(id="capture-1",adapter="gmail",type="email_viewed",
                title="Flight tickets",occurred_at=BASE+timedelta(seconds=60),
                data={"data":{"subject":"Flight tickets","body":"departure airport boarding reservation"}})])
        built=build_items(rows)
        self.assertEqual(len(built.items),1)
        with self.sessions.begin() as db:
            enrich(db,built.items,rows)
        self.assertIn("Keywords:",built.items[0].text)
        self.assertIn("airport",built.items[0].text)


    def test_batch_deadline_and_count_use_a_controllable_clock(self):
        from unittest.mock import patch
        from backend.context.job import ContextJob
        clock=[0.]
        with patch("backend.context.job.monotonic",side_effect=lambda:clock[0]):
            runner=ContextJob(self.sessions,encode,"test")
            for _ in range(31):
                runner.trigger()
            self.assertFalse(runner._due())
            clock[0]=19.99
            self.assertFalse(runner._due())
            clock[0]=20.
            self.assertTrue(runner._due())
            runner._pending=31
            runner._first=20.
            runner.trigger()
            self.assertTrue(runner._due())

    def test_only_hourly_and_manual_jobs_classify_or_call_review(self):
        from unittest.mock import patch
        from backend.context.job import ContextJob
        from backend.server.jobs import Job
        runner=ContextJob(self.sessions,encode,"test")
        with patch("backend.context.job.pipeline.run",return_value={"changed":False}) as run, \
                patch("backend.context.job.review.run",return_value={"changed":False}) as review:
            runner.run_now()
            self.assertNotIn("classify_contexts",run.call_args.kwargs)
            review.assert_not_called()
            runner.run_now(Job("manual",0,None,0))
            self.assertTrue(review.call_args.kwargs["defer_latest"])
            runner.review(Job("hourly",1,None,0))
            self.assertFalse(review.call_args.kwargs["defer_latest"])
