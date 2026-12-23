"""Every above-threshold pair gets an independent boolean decision."""
from types import SimpleNamespace
from unittest.mock import Mock
import numpy as np
import faiss
from sqlalchemy import select
import tempfile
import unittest
from pathlib import Path
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from backend.database.main import initialize_database
from backend.server.jobs import Job

def job():
    return Job("test-link", 1, None, 0)

class DatabaseTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.engine = create_engine(f"sqlite:///{self.root / 'test.db'}")
        self.addCleanup(self.engine.dispose)
        initialize_database(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
    def rows(self, model):
        with self.sessions() as db:
            return list(db.scalars(select(model)))
from backend.AI import background
from backend.database.main import File, Chunk, Link, LinkRequest
from backend.fileTrack.pipeline import hash_file

class LinkingTests(DatabaseTest):
    def setUp(self):
        super().setUp()
        index = faiss.IndexIDMap2(faiss.IndexFlatIP(2))
        records = {}
        with self.sessions.begin() as db:
            for i in range(1, 17):
                path = self.root / f"file-{i}.txt"
                path.write_text(f"Robotics AI course experiment {i}")
                digest = hash_file(path)
                db.add(File(id=i, path=str(path), hash=digest, index_status="indexed"))
                db.flush()
                db.add(Chunk(id=i, file_id=i, chunk_index=0))
                vec = np.array([[0, 1] if i == 16 else [1, 0]],dtype=np.float32)
                index.add_with_ids(vec, np.array([i],dtype=np.int64))
                records[str(i)] = {"chunk_ids":[i], "hash":digest}
                if i == 1:self.digest = digest
            db.add(LinkRequest(file_id=1,digest=self.digest))
        store = SimpleNamespace(reload=lambda:None, records=records, file_index=index, chunk_index=index,
            contains=lambda i,h: records.get(str(i),{}).get("hash")==h)
        self.search = SimpleNamespace(embeddings=store, _read_chunk=lambda file,chunk,cache: "Robot perception and machine learning.")

    def drain(self, generate):
        calls = []
        for _ in range(10):
            result = background.link(job(),self.sessions,self.search,1,self.digest,generate)
            calls.append(result)
            if not result["remaining"]:return calls
        self.fail("Pending linking did not finish")

    def test_all_fourteen_candidates_can_be_linked_across_queue_jobs(self):
        generate=Mock(return_value=background.Validation(related=True))
        results=self.drain(generate)
        self.assertEqual(generate.call_count,14)
        self.assertEqual(sum(r["saved"] for r in results),14)
        self.assertTrue(all(r["processed"] <= background.PAIRS_PER_JOB for r in results))
        self.assertEqual(len(self.rows(Link)),14)
        self.assertEqual(self.rows(LinkRequest),[])
        self.assertEqual(set(generate.call_args.args[1]),{"source","target"})

    def test_negative_decisions_are_cached_and_not_saved_as_user_rejections(self):
        generate=Mock(return_value=background.Validation(related=False))
        self.drain(generate)
        self.assertEqual(generate.call_count,14)
        self.assertFalse(self.rows(Link))
        generate.reset_mock()
        self.drain(generate)
        generate.assert_not_called()

    def test_user_decision_during_inference_is_preserved(self):
        def decide(*args,**kwargs):
            with self.sessions.begin() as db:
                if not db.get(Link,(1,2)):
                    db.add(Link(source_id=1,target_id=2,decision="accepted",explanation="User choice"))
            return background.Validation(related=False)
        self.drain(decide)
        self.assertEqual(self.rows(Link)[0].decision,"accepted")

    def test_changed_target_is_reconsidered_after_a_negative_decision(self):
        self.drain(Mock(return_value=background.Validation(related=False)))
        with self.sessions.begin() as db:
            target = db.get(File,2)
            path = self.root / "file-2.txt"
            path.write_text("Changed robotics perception research")
            target.hash = hash_file(path)
            self.search.embeddings.records["2"]["hash"] = target.hash
        generate = Mock(return_value=background.Validation(related=True))
        self.drain(generate)
        self.assertEqual(generate.call_count,1)
        self.assertEqual(len(self.rows(Link)),1)

    def test_cancellation_keeps_pending_request(self):
        from concurrent.futures import CancelledError
        current = job()
        def cancel(*args, **kwargs):
            current.cancelled.set()
            return background.Validation(related=True)
        with self.assertRaises(CancelledError):
            background.link(current,self.sessions,self.search,1,self.digest,cancel)
        self.assertFalse(self.rows(Link))
        self.assertEqual(len(self.rows(LinkRequest)),1)

    def test_user_link_block_unblock_and_version_specific_unlink(self):
        from backend.server.main import Server, RequestError
        server = Server(None, self.sessions, self.search)
        self.addCleanup(server.close)
        server.create_link({"source":2, "target":1})
        [edge] = server.file_graph({})["links"]
        self.assertEqual(edge["created_by"], "User")
        self.drain(Mock(return_value=background.Validation(related=False)))
        self.assertEqual(len(self.rows(Link)), 1)
        server.decide_link({**edge, "decision":"rejected"})
        self.assertEqual(server.file_graph({})["links"], [])
        self.assertEqual(len(server.file_graph({})["blocked"]), 1)
        with self.assertRaises(RequestError):
            server.create_link({"source":2, "target":1})
        with self.sessions.begin() as db:
            file = db.get(File,2)
            path = Path(file.path)
            path.write_text("New version")
            file.hash = hash_file(path)
            self.search.embeddings.records["2"]["hash"] = file.hash
        self.drain(Mock(side_effect=AssertionError("Blocked pair reached model")))
        server.decide_link({**edge, "decision":"unblock"})
        self.drain(Mock(return_value=background.Validation(related=True)))
        [edge] = server.file_graph({})["links"]
        self.assertEqual(edge["created_by"], "AI")
        server.decide_link({**edge, "decision":"unlink"})
        self.drain(Mock(side_effect=AssertionError("Unchanged pair relinked")))
        self.assertFalse(self.rows(Link))

    def test_block_during_inference_wins(self):
        with self.sessions.begin() as db:
            db.add(Link(source_id=2,target_id=1,created_by="AI",source_hash="old",target_hash=self.digest))
        def block(*args, **kwargs):
            with self.sessions.begin() as db:
                db.get(Link,(2,1)).decision = "rejected"
            return background.Validation(related=True)
        self.drain(block)
        with self.sessions() as db:
            self.assertEqual(db.get(Link,(2,1)).decision,"rejected")
            self.assertIsNone(db.get(Link,(1,2)))
