from concurrent.futures import CancelledError
from datetime import timedelta
from threading import Event
from unittest.mock import Mock
import unittest

from sqlalchemy import select

from backend.AI import background, tools
from backend.database.main import Recap, RuntimeState
from backend.server.jobs import Queue, Schedule, ASSIST, LINK, REVIEW, USER
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.context import pipeline
from backend.database.main import DesktopActivity, initialize_database
from backend.server.jobs import Job

BASE = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


def job():
    return Job("review", 1, None, 0)


def encode(texts):
    return [[0, 1] if "passport" in t.lower() else [1, 0] for t in texts]


class DatabaseTest(unittest.TestCase):
    """A fresh database; windows become segments through the context pipeline (backend/context)."""
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.engine = create_engine(f"sqlite:///{Path(folder.name) / 'test.db'}")
        self.addCleanup(self.engine.dispose)
        initialize_database(self.engine)
        self.sessions = sessionmaker(bind=self.engine)

    def window(self, title, start, seconds=60, kind="active", app="Code"):
        with self.sessions.begin() as db:
            row = DesktopActivity(application=app, window_title=title, type=kind,
                                  started_at=BASE + timedelta(seconds=start),
                                  ended_at=BASE + timedelta(seconds=start + seconds))
            db.add(row)
            db.flush()
            return row.id

    def batch(self):
        return pipeline.run(self.sessions, encode, "test", now=BASE + timedelta(minutes=12))

    def rows(self, cls):
        with self.sessions() as db:
            return list(db.scalars(select(cls).order_by(*cls.__table__.primary_key)))


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.time, self.allowed = 0, True
        self.queue = Queue(lambda: self.time, lambda: {"optionalAllowed": self.allowed})
        self.addCleanup(self.queue.close)

    def test_priority_dependency_nonpreemption_and_cancel(self):
        started, finish = Event(), Event()
        order = []
        def hold(work):
            started.set()
            finish.wait(3)
            order.append("running")
        first = self.queue.submit("running", ASSIST, hold)
        self.assertTrue(started.wait(2))
        def record(work):
            order.append(work.key)
        last = self.queue.submit("recap", ASSIST, record)
        link = self.queue.submit("link", LINK, record)
        self.queue.submit("classify", REVIEW, record)
        self.queue.submit("chat", USER, record)
        self.assertIs(self.queue.submit("link", LINK, record), link)
        self.queue.submit("dependent", USER, record, [link])
        cancelled = self.queue.submit("other", USER, record)
        self.assertTrue(self.queue.cancel(cancelled.id))
        finish.set()
        last.future.result(3)
        self.assertTrue(first.future.done())
        self.assertEqual(order, ["running","link","chat","dependent","classify","recap"])
        with self.assertRaises(CancelledError):
            cancelled.future.result()

    def test_defer_aging_failure_and_user_promotion(self):
        self.allowed = False
        calls = []
        def record(j):
            calls.append(j.key)
        old = self.queue.submit("old", ASSIST, record)
        promoted = self.queue.submit("manual", REVIEW, record)
        self.queue.submit("manual", USER, record).future.result(2)
        self.assertEqual(promoted.priority, USER)
        self.assertEqual(old.state, "deferred")
        self.time = 500
        self.allowed = True
        self.queue.submit("new", USER, record).future.result(2)
        self.assertEqual(calls, ["manual", "old", "new"])
        fail = self.queue.submit("error", USER, Mock(side_effect=ValueError("bad")))
        with self.assertRaises(RuntimeError):
            self.queue.submit("skip", LINK, record, [fail]).future.result(2)
        self.assertEqual(fail.error, "bad")

    def test_deferred_dependency_inherits_user_priority(self):
        self.allowed = False
        first = self.queue.submit("load", LINK, lambda j: j.priority)
        second = self.queue.submit("retrieve", LINK, lambda j: j.priority, [first])
        chat = self.queue.submit("chat", USER, lambda j: "ok", [second])
        self.assertEqual(chat.future.result(2), "ok")
        self.assertEqual((first.future.result(), second.future.result()), (USER, USER))

    def test_budget_distinguishes_resident_model_and_cache(self):
        import os
        from unittest.mock import patch
        from backend.server import jobs
        with patch.dict(os.environ, {"CORE_MAX_RSS_MIB": "1", "SECOND_BRAIN_N_CTX": "4096",
                                     "CORE_KV_KIB_PER_TOKEN": "128", "CORE_RESERVE_MIB": "invalid"}):
            with patch.object(jobs.llm, "_model", None):
                cold = jobs.budget()
            with patch.object(jobs.llm, "_model", object()):
                warm = jobs.budget()
        self.assertFalse(warm["optionalAllowed"])
        self.assertEqual(warm["reserveMiB"], 768)
        self.assertEqual(warm["estimatedKVMiB"], 512)
        self.assertEqual(cold["estimatedExtraMiB"] - warm["estimatedExtraMiB"], cold["ggufMiB"])
        self.assertIsNone(warm["gpuMemoryMiB"])
        self.assertIsNone(warm["gpuUtilization"])

    def test_gpu_headroom_is_separate_from_ram_and_utilization(self):
        from unittest.mock import patch
        from backend.server import jobs
        with patch.object(jobs.llm, "inference_device", return_value="gpu-offload"), \
                patch.object(jobs, "_nvidia_stats", return_value=(6141, 64, 12)):
            budget = jobs.budget()
        self.assertFalse(budget["optionalAllowed"])
        self.assertEqual((budget["gpuMemoryMiB"], budget["gpuFreeMiB"], budget["gpuUtilization"]), (6141,64,12))

    def test_cancel_during_work(self):
        started = Event()
        def work(j):
            started.set()
            j.cancelled.wait(2)
            j.check()
        active = self.queue.submit("stop", REVIEW, work)
        self.assertTrue(started.wait(1))
        self.queue.cancel(active.id)
        with self.assertRaises(CancelledError):
            active.future.result(1)


class ScheduleTests(DatabaseTest):
    def test_deadlines_no_duplicates_and_restart(self):
        clock, queue = [0], Mock()
        def restart():
            return Schedule(self.sessions, queue, "review_work", "assist_work", lambda: clock[0])
        run = restart()
        clock[0] = 3599
        run.tick()
        queue.submit.assert_not_called()
        run = restart()
        for clock[0] in (3600, 3600, 7199, 7200, 7201):
            run.tick()
        self.assertEqual([c.args[0] for c in queue.submit.call_args_list], ["review","review","assist"])
        clock[0] = 14500
        run = restart()
        run.tick()
        self.assertEqual(queue.submit.call_count, 3)
        self.assertEqual(run.due, {"review": 18000, "assist": 21600})

    def test_combined_opportunity_reviews_first_and_suppresses_duplicates(self):
        from backend.database.main import Context
        clock = [0]
        queue = Queue(resources=lambda: {"optionalAllowed":True})
        self.addCleanup(queue.close)
        with self.sessions.begin() as db:
            db.add(RuntimeState(key="recaps", value=True))
        self.window("Core retrieval work", 0, 640)
        self.batch()
        entered, resume, finished = Event(), Event(), Event()
        calls = []
        def classify(j):
            from backend.context import review
            entered.set()
            resume.wait(3)
            self.batch()
            # a segment that opened its own context is not a question for the local model
            review.run(self.sessions, "test", j, Mock(side_effect=AssertionError()), BASE + timedelta(hours=1))
            calls.append("review")
        def draft(j):
            self.assertEqual(len(self.rows(Context)), 1)
            background.assist(j, self.sessions, BASE+timedelta(hours=1),
                              Mock(return_value=background.Draft(text="Review retrieval work", citations=[1])))
            calls.append("draft")
            finished.set()
        run = Schedule(self.sessions, queue, classify, draft, lambda: clock[0])
        clock[0] = 7200
        run.tick()
        self.assertTrue(entered.wait(2))
        clock[0] = 14400
        run.tick()
        resume.set()
        self.assertTrue(finished.wait(3))
        self.assertEqual(calls, ["review", "draft"])
        self.assertEqual(len(self.rows(Recap)), 1)

    def test_no_recap_without_evidence_or_when_disabled_mid_call(self):
        generate = Mock(side_effect=AssertionError())
        with self.sessions.begin() as db:
            db.add(RuntimeState(key="recaps",value=True))
        self.window("New Tab", 0, app="Google Chrome")  # a title that says nothing
        self.batch()
        background.assist(job(), self.sessions, BASE+timedelta(hours=1), generate)
        def disable(prompt, payload, schema):
            self.assertEqual(payload["activities"][0]["refs"], [["desktop_activities",2]])
            with self.sessions.begin() as db:
                db.get(RuntimeState,"recaps").value = False
            return background.Draft(text="Check the tests.",citations=[1])
        self.window("Core tests", 3)
        self.batch()
        background.assist(job(), self.sessions, BASE+timedelta(hours=1), disable)
        self.assertEqual(self.rows(Recap), [])

    def test_recap_opt_in_provenance_and_dedup(self):
        generate = Mock(return_value=background.Draft(text="Review vector retrieval.", citations=[1]))
        now = BASE + timedelta(minutes=50)
        self.window("vector retrieval", 0)
        self.batch()
        background.assist(job(), self.sessions, now, generate)
        generate.assert_not_called()
        with self.sessions.begin() as db:
            db.add(RuntimeState(key="recaps", value=True))
        background.assist(job(), self.sessions, now, generate)
        background.assist(job(), self.sessions, now+timedelta(hours=2), generate)
        generate.assert_called_once()
        with self.sessions() as db:
            self.assertEqual(db.scalar(select(Recap)).sources[0]["refs"], [["desktop_activities",1]])


class ToolTests(unittest.TestCase):
    def test_web_exact_consent_and_errors(self):
        call = tools.Call(tool="web", query="FAISS tutorial")
        web = Mock(return_value=[dict(url="https://example.org", title="Tutorial", content="Learn indexing")])
        result = tools.run(job(), "test", None, None, None, "other", web, Mock(return_value=call))
        self.assertEqual(result["approvalRequired"]["query"], call.query)
        web.assert_not_called()
        result = tools.run(job(), "test", None, None, None, call.query, web,
                           Mock(side_effect=[call, tools.Answer(answer="Learn [1]")]))
        self.assertEqual(result["sources"][0]["tool"], "web")
        self.assertEqual(result["cited"], [1])
        web.assert_called_once_with(call.query)
        with self.assertRaises(ValueError):
            tools.run(job(), "x", None, None, None, generate=Mock(return_value=tools.Call(tool="delete")))
        with self.assertRaises(ValueError):
            tools.run(job(), "x", None, None, None, generate=Mock(return_value=tools.Answer(answer="[1]")))

    def test_web_provider_requires_configuration_and_validates_hits(self):
        import os
        import httpx
        from contextlib import nullcontext
        from unittest.mock import patch
        call = tools.Call(tool="web", query="FAISS tutorial")
        provider = "https://search.example.org/search"
        with patch.dict(os.environ, {"CORE_SEARCH_ENDPOINT": "http://search.example.org/search"}):
            with self.assertRaises(ValueError):
                tools.run(job(), "test", None, None, None, generate=Mock(return_value=call))
        with patch.dict(os.environ, {"CORE_SEARCH_ENDPOINT": provider}), patch.object(httpx, "stream") as stream:
            result = tools.run(job(), "test", None, None, None, generate=Mock(return_value=call))
            self.assertEqual(result["approvalRequired"]["provider"], "search.example.org")
            stream.assert_not_called()
            stream.return_value = nullcontext(httpx.Response(200, request=httpx.Request("GET", provider),
                json={"results": [{"url": "file:///a", "title": "x", "content": "invalid"}]}))
            with self.assertRaises(ValueError):
                tools.web_search(call.query)
            self.assertEqual(stream.call_args.kwargs["params"], {"q":call.query, "format":"json"})

    def test_retrieve_status_and_cancellation(self):
        from backend.tests.test_rag import hit
        search = Mock(return_value=[hit("Local reference")])
        status = Mock(return_value=dict(chunks=4,files={"indexed":1}))
        gen = Mock(side_effect=[tools.Call(tool="retrieve",query="reference"), tools.Call(tool="status"),
                                tools.Answer(answer="See [2]")])
        result = tools.run(job(),"test",search,status,None,generate=gen)
        self.assertEqual(result["sources"][0]["chunk"], 70)
        active = job()
        active.cancelled.set()
        with self.assertRaises(CancelledError):
            tools.run(active,"test",search,status,None,generate=gen)
