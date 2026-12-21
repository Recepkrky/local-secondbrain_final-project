"""context_flow_v3 rebuilds tables; every row and every link to a segment must survive it."""
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from backend.database.main import Context, DesktopActivity, Segment, initialize_database
from backend.database.migrations import (
    CHUNK_TEXTS_REVISION, CONTEXT_FLOW_REVISION, FILES_OUT_REVISION, FULLTEXT_REVISION,
    INSIGHTS_REVISION, REMINDERS_REVISION, REMINDERS_SOURCES_REVISION, REVISION, RUNTIME_REVISION,
)

# The three tables as source_history_v2 created them.
OLD_TABLES = {
    "contexts": """CREATE TABLE contexts (
        id INTEGER NOT NULL, name VARCHAR NOT NULL, description VARCHAR NOT NULL, working_summary VARCHAR,
        status VARCHAR NOT NULL, project_id INTEGER, created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL,
        PRIMARY KEY (id), FOREIGN KEY(project_id) REFERENCES projects (id))""",
    "segments": """CREATE TABLE segments (
        id INTEGER NOT NULL, context_id INTEGER NOT NULL, started_at DATETIME NOT NULL, ended_at DATETIME,
        status VARCHAR DEFAULT 'active' NOT NULL, summary VARCHAR, decisions JSON NOT NULL,
        unfinished_work JSON NOT NULL, PRIMARY KEY (id), UNIQUE (id, context_id),
        CHECK (status IN ('active','suspended','closed')), CHECK (ended_at IS NULL OR ended_at >= started_at),
        FOREIGN KEY(context_id) REFERENCES contexts (id))""",
    "desktop_activities": """CREATE TABLE desktop_activities (
        id INTEGER NOT NULL, capture_id VARCHAR NOT NULL, platform VARCHAR NOT NULL, application VARCHAR,
        window_title VARCHAR, file_id INTEGER, type VARCHAR NOT NULL, started_at DATETIME NOT NULL,
        ended_at DATETIME, data JSON NOT NULL, context_id INTEGER, segment_id INTEGER,
        assignment_status VARCHAR DEFAULT 'pending' NOT NULL, assignment_reason VARCHAR,
        assignment_scores JSON NOT NULL, assignment_method VARCHAR, assigned_at DATETIME,
        assignment_error VARCHAR, assignment_model VARCHAR, assignment_revision INTEGER DEFAULT '0' NOT NULL,
        PRIMARY KEY (id),
        CHECK (assignment_status IN ('pending','processing','assigned','unassigned','error')),
        CHECK (assignment_method IS NULL OR assignment_method IN ('classifier','rule','user')),
        CHECK (segment_id IS NULL OR context_id IS NOT NULL),
        CHECK (assignment_status != 'assigned' OR context_id IS NOT NULL),
        CHECK (assignment_status != 'unassigned' OR context_id IS NULL),
        CHECK (assignment_revision >= 0),
        FOREIGN KEY(segment_id, context_id) REFERENCES segments (id, context_id),
        CHECK (ended_at IS NULL OR ended_at >= started_at), UNIQUE (capture_id),
        FOREIGN KEY(file_id) REFERENCES files (id) ON DELETE SET NULL,
        FOREIGN KEY(context_id) REFERENCES contexts (id),
        FOREIGN KEY(segment_id) REFERENCES segments (id) ON DELETE SET NULL)""",
}


class ContextFlowMigrationTest(unittest.TestCase):

    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / "old.db"
        engine = create_engine(f"sqlite:///{self.path}")
        initialize_database(engine)
        engine.dispose()
        # Take the database back to source_history_v2, with a context, a segment, and a row inside it.
        db = sqlite3.connect(self.path)
        try:
            db.execute("PRAGMA foreign_keys=OFF")
            for name, ddl in OLD_TABLES.items():
                db.execute(f'DROP TABLE "{name}"')
                db.execute(ddl)
            db.execute("DELETE FROM core_schema_version WHERE revision=?", (CONTEXT_FLOW_REVISION,))
            db.execute("INSERT INTO contexts VALUES (1, 'Thesis', '', NULL, 'paused', NULL,"
                       " '2026-12-01 10:00:00', '2026-12-01 10:00:00')")
            db.execute("INSERT INTO segments (id, context_id, started_at, status, decisions, unfinished_work)"
                       " VALUES (7, 1, '2026-12-01 10:00:00', 'closed', '[]', '[]')")
            db.execute("INSERT INTO desktop_activities (id, capture_id, platform, application, window_title, type,"
                       " started_at, ended_at, data, context_id, segment_id, assignment_status, assignment_scores,"
                       " assignment_method) VALUES (3, 'c-3', 'darwin', 'Code', 'main.py — core', 'active',"
                       " '2026-12-01 10:00:00', '2026-12-01 10:05:00', '{}', 1, 7, 'assigned', '[]', 'classifier')")
            db.commit()
        finally:
            db.close()
        self.engine = create_engine(f"sqlite:///{self.path}")
        self.sessions = sessionmaker(bind=self.engine)

    def tearDown(self) -> None:
        self.engine.dispose()
        self.folder.cleanup()

    def test_rows_and_segment_links_survive(self) -> None:
        initialize_database(self.engine)
        initialize_database(self.engine)  # applied once
        with self.sessions() as db:
            row = db.get(DesktopActivity, 3)
            self.assertEqual((row.segment_id, row.context_id, row.assignment_status), (7, 1, "assigned"))
            self.assertEqual(db.get(Segment, 7).context_id, 1)
            context = db.get(Context, 1)
            self.assertEqual((context.status, context.name_source), ("active", "user"))  # 'paused' is not a status
        with self.engine.connect() as db:
            revisions = {r for (r,) in db.exec_driver_sql("SELECT revision FROM core_schema_version")}
            self.assertEqual(
                revisions,
                {REVISION, CONTEXT_FLOW_REVISION, RUNTIME_REVISION, REMINDERS_REVISION, INSIGHTS_REVISION,
                 FULLTEXT_REVISION, FILES_OUT_REVISION, CHUNK_TEXTS_REVISION, REMINDERS_SOURCES_REVISION},
            )
            self.assertEqual(db.exec_driver_sql("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.exec_driver_sql("PRAGMA foreign_keys").scalar(), 1)

    def test_segments_can_wait_without_a_context(self) -> None:
        initialize_database(self.engine)
        now = datetime.now(timezone.utc)
        with self.sessions.begin() as db:
            segment = Segment(started_at=now, title="LinkedIn", active_seconds=150.0)
            db.add(segment)
            db.flush()
            db.add(DesktopActivity(started_at=now, type="active", application="Safari", segment_id=segment.id,
                                   assignment_status="unassigned"))
        with self.sessions.begin() as db:
            # moving a segment is one update of the segment and one of its rows, in either order
            segment = db.scalar(select(Segment).where(Segment.title == "LinkedIn"))
            segment.context_id, segment.assignment_method, segment.assignment_reason = 1, "similarity", "0.81"
            for row in db.scalars(select(DesktopActivity).where(DesktopActivity.segment_id == segment.id)):
                row.context_id, row.assignment_status, row.assignment_method = 1, "assigned", "similarity"
        with self.sessions() as db:
            row = db.scalar(select(DesktopActivity).where(DesktopActivity.application == "Safari"))
            self.assertEqual((row.context_id, row.assignment_method), (1, "similarity"))

    def test_new_rules_are_enforced(self) -> None:
        initialize_database(self.engine)
        now = datetime.now(timezone.utc)
        for invalid in (Context(name="x", status="paused"), Context(name="x", name_source="guess"),
                        Segment(started_at=now, assignment_method="rule")):  # a method needs a context
            with self.assertRaises(IntegrityError), self.sessions.begin() as db:
                db.add(invalid)


class RuntimeMigrationTest(unittest.TestCase):
    def test_populated_v3_preserves_non_folder_rows(self):
        from backend.database.main import (Project, File, Chunk, Link, BrowserResource,
                                           BrowserCaptureRecord, FileEvent, MediaSpanRecord)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.db"
            engine = create_engine(f"sqlite:///{path}")
            initialize_database(engine)
            now = datetime.now(timezone.utc)
            original = path.with_suffix(".txt")
            original.write_text("keep")
            with sessionmaker(engine).begin() as db:
                db.add(Project(id=1, name="Core", root_path=directory))
                db.add(Context(id=1, name="Core"))
                db.add(BrowserResource(id=1, identity_key="x", event_id="x", main_type="event",
                                       adapter="gmail", type="sent", occurred_at=now, url="x", title="x", data={}))
                db.flush()
                db.add(Segment(id=1, started_at=now, context_id=1, assignment_method="user"))
                db.add(File(id=1, project_id=1, path=str(original), hash="abc"))
                db.flush()
                db.add_all([Chunk(file_id=1, chunk_index=0), Link(source_id=1, target_id=1),
                            BrowserCaptureRecord(id="x", resource_id=1, occurred_at=now, payload_hash="x", segment_id=1),
                            DesktopActivity(type="active", started_at=now, file_id=1, segment_id=1),
                            FileEvent(type="indexed", path=str(original), occurred_at=now, file_id=1),
                            MediaSpanRecord(platform="test", application="audio", started_at=now, ended_at=now)])
            with engine.begin() as db:
                db.exec_driver_sql("DELETE FROM core_schema_version WHERE revision=?", (RUNTIME_REVISION,))
                # Recreate the two-column v3 file relationship and both historical names.
                db.exec_driver_sql("ALTER TABLE links RENAME TO edges_fixture")
                db.exec_driver_sql("CREATE TABLE links (source_id REFERENCES files(id), target_id REFERENCES files(id), PRIMARY KEY (source_id, target_id))")
                db.exec_driver_sql("INSERT INTO links SELECT source_id, target_id FROM edges_fixture")
                db.exec_driver_sql("DROP TABLE edges_fixture")
                db.exec_driver_sql("CREATE TABLE folders (id INTEGER PRIMARY KEY)")
                db.exec_driver_sql("CREATE TABLE folder_files (folder_id REFERENCES folders(id))")
                db.exec_driver_sql("CREATE TABLE virtualfolders (id INTEGER PRIMARY KEY)")
                db.exec_driver_sql("CREATE TABLE virtualfolderfiles (folder_id REFERENCES virtualfolders(id), file_id REFERENCES files(id))")
                db.exec_driver_sql("INSERT INTO virtualfolders VALUES (1)")
                db.exec_driver_sql("INSERT INTO virtualfolderfiles VALUES (1,1)")
            initialize_database(engine)
            initialize_database(engine)
            with engine.connect() as db:
                for model in (Project, File, Chunk, Link, BrowserResource, BrowserCaptureRecord, Context,
                              Segment, DesktopActivity, FileEvent, MediaSpanRecord):
                    self.assertEqual(len(db.execute(select(model)).all()), 1)
                self.assertFalse(db.exec_driver_sql("SELECT name FROM sqlite_master WHERE name LIKE '%folder%'").all())
                self.assertEqual(db.exec_driver_sql("PRAGMA foreign_key_check").all(), [])
                self.assertEqual(db.exec_driver_sql("SELECT decision FROM links").scalar(), "accepted")
            [backup] = path.parent.glob("*.before-v4-*.db")
            from contextlib import closing
            with closing(sqlite3.connect(backup)) as copy:
                self.assertEqual(copy.execute("SELECT * FROM virtualfolderfiles").fetchall(), [(1, 1)])
                self.assertEqual(copy.execute("SELECT * FROM links").fetchall(), [(1, 1)])
                self.assertEqual(copy.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(original.read_text(), "keep")
            engine.dispose()


class RemindersMigrationTest(unittest.TestCase):
    def test_v4_database_gets_reminder_tables_and_keeps_existing_rows(self) -> None:
        from backend.database.main import File, Reminder, ReminderSuggestion

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "v4.db"
            engine = create_engine(f"sqlite:///{path}")
            initialize_database(engine)
            with sessionmaker(engine).begin() as db:
                db.add(Context(id=1, name="Thesis"))
                db.add(File(id=1, path="/tmp/notes.md", hash="h1", index_status="indexed"))
            # Simulate an existing v4 database before reminders_v5 existed.
            with engine.begin() as db:
                db.exec_driver_sql("DROP TABLE reminder_suggestions")
                db.exec_driver_sql("DROP TABLE reminders")
                db.exec_driver_sql("DELETE FROM core_schema_version WHERE revision=?", (REMINDERS_REVISION,))

            initialize_database(engine)
            initialize_database(engine)  # idempotent

            with sessionmaker(engine)() as db:
                self.assertEqual(db.get(Context, 1).name, "Thesis")
                self.assertEqual(db.get(File, 1).path, "/tmp/notes.md")
                self.assertEqual(list(db.scalars(select(Reminder))), [])
                self.assertEqual(list(db.scalars(select(ReminderSuggestion))), [])

            with engine.connect() as db:
                revisions = {r for (r,) in db.exec_driver_sql("SELECT revision FROM core_schema_version")}
                self.assertIn(REMINDERS_REVISION, revisions)
                self.assertEqual(db.exec_driver_sql("PRAGMA foreign_key_check").fetchall(), [])
            # Verify CHECK constraints are active on the migrated tables.
            with self.assertRaises(IntegrityError), sessionmaker(engine).begin() as db:
                db.add(Reminder(title="x", repeat="yearly"))
            engine.dispose()


class InsightsMigrationTest(unittest.TestCase):
    def test_v5_database_gets_insights_tables_and_keeps_existing_rows(self) -> None:
        from backend.database.main import File, Insight, Reminder, Summary

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "v5.db"
            engine = create_engine(f"sqlite:///{path}")
            initialize_database(engine)
            with sessionmaker(engine).begin() as db:
                db.add(Context(id=1, name="Thesis"))
                db.add(File(id=1, path="/tmp/notes.md", hash="h1", index_status="indexed"))
                db.add(Reminder(title="Keep me"))
            # Simulate an existing v5 database before insights_v6 existed.
            with engine.begin() as db:
                db.exec_driver_sql("DROP TABLE insights")
                db.exec_driver_sql("DROP TABLE summaries")
                db.exec_driver_sql("DELETE FROM core_schema_version WHERE revision=?", (INSIGHTS_REVISION,))

            initialize_database(engine)
            initialize_database(engine)  # idempotent

            with sessionmaker(engine)() as db:
                self.assertEqual(db.get(Context, 1).name, "Thesis")
                self.assertEqual(db.get(File, 1).path, "/tmp/notes.md")
                self.assertEqual(len(list(db.scalars(select(Reminder)))), 1)
                self.assertEqual(list(db.scalars(select(Summary))), [])
                self.assertEqual(list(db.scalars(select(Insight))), [])

            with engine.connect() as db:
                revisions = {r for (r,) in db.exec_driver_sql("SELECT revision FROM core_schema_version")}
                self.assertIn(INSIGHTS_REVISION, revisions)
                self.assertEqual(db.exec_driver_sql("PRAGMA foreign_key_check").fetchall(), [])

            with self.assertRaises(IntegrityError), sessionmaker(engine).begin() as db:
                db.add(Summary(scope="invalid", ref_id=1, text="x", input_hash="h"))
            with self.assertRaises(IntegrityError), sessionmaker(engine).begin() as db:
                db.add(Insight(signal="returned", need="n", title="t", status="bogus", dedupe_key="k", input_hash="h"))
            engine.dispose()


class FilesOutOfContextsMigrationTest(unittest.TestCase):
    def test_file_events_leave_segments_and_file_only_segments_go(self) -> None:
        from datetime import datetime, timezone
        from backend.database.main import FileEvent, MediaSpanRecord, Summary

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "v7.db"
            engine = create_engine(f"sqlite:///{path}")
            initialize_database(engine)
            now = datetime(2026, 12, 19, 10, tzinfo=timezone.utc)
            with sessionmaker(engine).begin() as db:
                db.add(Context(id=1, name="Thesis"))
                db.add_all([Segment(id=1, context_id=1, started_at=now, ended_at=now, status="closed"),
                            Segment(id=2, context_id=1, started_at=now, ended_at=now, status="closed")])
                db.flush()
                db.add(DesktopActivity(platform="darwin", application="Code", window_title="main.py", type="active",
                                       started_at=now, ended_at=now, segment_id=1, context_id=1))
                db.add_all([FileEvent(type="indexed", path="/a.md", occurred_at=now, segment_id=1, context_id=1),
                            FileEvent(type="deleted", path="/b.md", occurred_at=now, segment_id=2, context_id=1)])
                db.add(MediaSpanRecord(platform="darwin", application="Music", title="Song", started_at=now, ended_at=now, segment_id=2))
                db.add(Summary(scope="segment", ref_id=2, text="Indexed b.md", input_hash="h"))
            # As an existing v7 database before this revision.
            with engine.begin() as db:
                db.exec_driver_sql("DELETE FROM core_schema_version WHERE revision=?", (FILES_OUT_REVISION,))

            initialize_database(engine)
            initialize_database(engine)  # idempotent

            with sessionmaker(engine)() as db:
                events = list(db.scalars(select(FileEvent)))
                self.assertTrue(all(e.segment_id is None and e.context_id is None for e in events))
                self.assertEqual({e.assignment_reason for e in events}, {"noise: file event"})
                self.assertEqual([s.id for s in db.scalars(select(Segment))], [1])  # the mixed one stays
                self.assertIsNone(db.scalar(select(MediaSpanRecord.segment_id)))
                self.assertEqual(list(db.scalars(select(Summary))), [])
            self.assertEqual(len(list(Path(directory).glob("v7.db.before-files-out-*.db"))), 1)
            engine.dispose()




class RetiredStorageCleanupTest(unittest.TestCase):
    def test_cleanup_backs_up_and_preserves_active_history_on_repeated_startup(self):
        from sqlalchemy import inspect
        from backend.database.main import RuntimeState
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "cleanup.db"
            engine = create_engine(f"sqlite:///{path}")
            try:
                initialize_database(engine)
                sessions = sessionmaker(bind=engine)
                now = datetime(2026, 12, 1, tzinfo=timezone.utc)
                with sessions.begin() as db:
                    segment = Segment(started_at=now, status="closed", title="Keep this work")
                    db.add(segment)
                    db.flush()
                    key = segment.id
                    db.add(DesktopActivity(started_at=now, type="active", segment_id=key,
                                           window_title="Keep this observation", data={}))
                    db.add(RuntimeState(key="recaps", value=True))
                    db.add(RuntimeState(key="keep-setting", value={"enabled": True}))
                    db.connection().exec_driver_sql("CREATE TABLE descriptions (key TEXT PRIMARY KEY)")
                    db.connection().exec_driver_sql("CREATE TABLE evidence (id INTEGER PRIMARY KEY, segment_id INTEGER REFERENCES segments(id), description TEXT REFERENCES descriptions(key))")
                    db.connection().exec_driver_sql("CREATE TABLE recaps (id INTEGER PRIMARY KEY, text TEXT)")
                    db.connection().exec_driver_sql("INSERT INTO descriptions VALUES ('old')")
                    db.connection().exec_driver_sql("INSERT INTO evidence VALUES (1, ?, 'old')", (key,))
                    db.connection().exec_driver_sql("INSERT INTO recaps VALUES (1, 'old recap')")
                for _ in range(2):
                    initialize_database(engine)
                self.assertFalse(set(inspect(engine).get_table_names()) & {"evidence", "descriptions", "recaps"})
                with sessions() as db:
                    self.assertEqual(db.get(Segment, key).title, "Keep this work")
                    self.assertEqual(db.scalar(select(DesktopActivity)).segment_id, key)
                    self.assertIsNone(db.get(RuntimeState, "recaps"))
                    self.assertEqual(db.get(RuntimeState, "keep-setting").value, {"enabled": True})
                    self.assertEqual(db.connection().exec_driver_sql("PRAGMA foreign_key_check").all(), [])
                backups = list(Path(folder).glob("cleanup.db.before-legacy-cleanup-*.db"))
                self.assertEqual(len(backups), 1)
                with sqlite3.connect(backups[0]) as backup:
                    self.assertEqual(backup.execute("SELECT text FROM recaps").fetchall(), [("old recap",)])
                    self.assertEqual(backup.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            finally:
                engine.dispose()


if __name__ == "__main__":
    unittest.main()
