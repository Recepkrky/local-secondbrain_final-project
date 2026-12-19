from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import sessionmaker

from backend.activity.browser.schema import BrowserCapture
from backend.activity.browser.storage import save_capture
from backend.database.main import (
    BrowserCaptureRecord, BrowserResource, Context, DesktopActivity, File, Project, Segment,
    initialize_database,
)
from backend.database.projects import find_project_id, register_project
from backend.server.http import create_app


def capture(**changes) -> dict:
    return {
        "schemaVersion": 1, "id": str(uuid4()), "itemId": "a" * 64,
        "mainType": "item", "adapter": "medium", "type": "article_viewed",
        "occurredAt": "2026-11-02T10:00:00.000Z", "url": "https://medium.com/test-123",
        "title": "Test article", "data": {"content": "Original text"}, **changes,
    }


class BrowserTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.engine = create_engine(f"sqlite:///{self.root / 'test.db'}", connect_args={"check_same_thread": False})
        self.sessions = sessionmaker(bind=self.engine)
        self.client_context = TestClient(create_app(self.sessions), base_url="http://127.0.0.1")
        self.client = self.client_context.__enter__()

    def tearDown(self) -> None:
        self.client_context.__exit__(None, None, None)
        self.engine.dispose()
        self.temp.cleanup()

    def post(self, payload: dict):
        return self.client.post("/events", json=payload, headers={"X-Second-Brain": "browser-extension"})

    def test_item_update_and_old_retry_never_restore_stale_content(self) -> None:
        old = capture()
        first = self.post(old).json()
        new = capture(occurredAt="2026-11-02T11:00:00.000Z", data={"content": "New text"})
        self.assertEqual(self.post(new).json()["resourceId"], first["resourceId"])
        self.assertTrue(self.post(old).json()["duplicate"])
        stale = capture(occurredAt="2026-11-02T09:00:00.000Z")
        self.assertFalse(self.post(stale).json()["updated"])
        with self.sessions() as database:
            self.assertEqual(len(list(database.scalars(select(BrowserResource)))), 1)
            self.assertEqual(database.get(BrowserResource, first["resourceId"]).data, {"content": "New text"})
            self.assertEqual(len(list(database.scalars(select(BrowserCaptureRecord)))), 3)

    def test_events_append_but_delivery_ids_are_idempotent_and_conflicts_rejected(self) -> None:
        event = capture(mainType="event")
        self.assertEqual(self.post(event).status_code, 200)
        self.assertTrue(self.post(event).json()["duplicate"])
        self.assertEqual(self.post({**event, "data": {"content": "Tampered"}}).status_code, 409)
        self.post(capture(mainType="event"))
        self.post(capture(itemId="b" * 64))
        with self.sessions() as database:
            self.assertEqual(len(list(database.scalars(select(BrowserResource)))), 3)

    def test_validation_and_local_request_guards(self) -> None:
        self.assertEqual(self.client.get("/health").json(), {"status": "ok"})
        for changes in ({"itemId": None}, {"id": "bad"}, {"schemaVersion": 2}, {"schemaVersion": True},
                        {"url": "https://evil.example/"}, {"extra": True},
                        {"occurredAt": "not a date"}, {"mainType": "other"}):
            self.assertEqual(self.post(capture(**changes)).status_code, 422, changes)
        self.assertEqual(self.client.post("/events", json=capture()).status_code, 403)
        self.assertEqual(self.client.post("/events", json=capture(), headers={
            "X-Second-Brain": "browser-extension", "Origin": "https://medium.com",
        }).status_code, 403)
        self.assertEqual(self.client.post("/events", json=capture(), headers={
            "X-Second-Brain": "browser-extension", "Origin": "chrome-extension://" + "a" * 32,
        }).status_code, 200)

    def test_concurrent_retries_create_one_resource_and_receipt(self) -> None:
        payload = BrowserCapture.model_validate(capture(mainType="event"))
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: save_capture(payload, self.sessions), range(8)))
        self.assertEqual(sum(not row["duplicate"] for row in results), 1)
        self.assertEqual(len({row["resourceId"] for row in results}), 1)

    def test_context_segments_and_activity_associations(self) -> None:
        now = datetime.now(timezone.utc)
        with self.sessions.begin() as database:
            context = Context(name="Learn JavaScript")
            database.add(context)
            database.flush()
            segments = [Segment(context_id=context.id, started_at=now) for _ in range(2)]
            database.add_all(segments)
            database.flush()
            # A segment belongs to one context, so an observation in it names that context too.
            database.add(DesktopActivity(started_at=now, type="window:activate", application="Code",
                                         context_id=context.id, segment_id=segments[0].id,
                                         data={"content": "Example"}))
        with self.sessions() as database:
            self.assertEqual(len(list(database.scalars(select(Segment)))), 2)
            self.assertIsNotNone(database.scalar(select(DesktopActivity)).segment_id)

    def test_receiver_and_watcher_can_initialize_together(self) -> None:
        fresh = create_engine(f"sqlite:///{self.root / 'concurrent.db'}")
        try:
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda _: initialize_database(fresh), range(8)))
            self.assertIn("browser_resources", inspect(fresh).get_table_names())
            self.assertIn("projects", inspect(fresh).get_table_names())
        finally:
            fresh.dispose()

    def test_projects_use_most_specific_root_and_backfill_existing_files(self) -> None:
        nested = self.root / "project" / "nested"
        nested.mkdir(parents=True)
        with self.sessions.begin() as database:
            file = File(path=str(nested / "notes.md"), hash="test")
            database.add(file)
        parent_id = register_project(nested.parent, sessions=self.sessions)
        nested_id = register_project(nested, sessions=self.sessions)
        with self.sessions() as database:
            self.assertEqual(database.scalar(select(File)).project_id, nested_id)
            self.assertEqual(find_project_id(database, nested.parent / "other.txt"), parent_id)
            self.assertIsNone(find_project_id(database, self.root / "outside.txt"))

    def test_legacy_folder_metadata_removed_after_backup(self) -> None:
        legacy = create_engine(f"sqlite:///{self.root / 'legacy.db'}")
        try:
            with legacy.begin() as connection:
                connection.exec_driver_sql("CREATE TABLE files (id INTEGER PRIMARY KEY, path VARCHAR, hash VARCHAR)")
                connection.exec_driver_sql("CREATE TABLE folders (id INTEGER PRIMARY KEY, name VARCHAR)")
                connection.exec_driver_sql("CREATE TABLE folder_files (folder_id INTEGER REFERENCES folders(id), "
                                           "file_id INTEGER REFERENCES files(id), PRIMARY KEY(folder_id,file_id))")
                connection.exec_driver_sql("INSERT INTO files VALUES (7, '/notes.txt', 'hash')")
                connection.exec_driver_sql("INSERT INTO folders VALUES (3, 'Research')")
                connection.exec_driver_sql("INSERT INTO folder_files VALUES (3,7)")
            initialize_database(legacy)
            initialize_database(legacy)
            with sessionmaker(bind=legacy)() as database:
                self.assertIsNone(database.get(File, 7).project_id)
            self.assertFalse({"folders", "folder_files", "virtualfolders", "virtualfolderfiles"}
                             .intersection(inspect(legacy).get_table_names()))
            [backup] = self.root.glob("legacy.db.before-v4-*.db")
            import sqlite3
            from contextlib import closing
            with closing(sqlite3.connect(backup)) as saved:
                self.assertEqual(saved.execute("SELECT * FROM folder_files").fetchall(), [(3, 7)])
        finally:
            legacy.dispose()


if __name__ == "__main__":
    unittest.main()
