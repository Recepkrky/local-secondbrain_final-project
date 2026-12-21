import hashlib
from importlib.util import find_spec
from pathlib import Path
import sqlite3
import tempfile
import unittest
from backend.database.test.main import schema_metadata, visualize_database
from backend.database.main import Base


class DiagramTests(unittest.TestCase):
    def test_live_reflection_matches_database_and_never_migrates_it(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "live.db"
            with sqlite3.connect(path) as db:
                db.executescript("""
                    CREATE TABLE contexts (id INTEGER PRIMARY KEY);
                    CREATE TABLE segments (id INTEGER PRIMARY KEY, context_id INTEGER REFERENCES contexts(id));
                    CREATE TABLE migration_only (key TEXT PRIMARY KEY);
                """)
            before = hashlib.sha256(path.read_bytes()).hexdigest()
            metadata = schema_metadata(path)
            self.assertEqual(set(metadata.tables), {"contexts", "segments", "migration_only"})
            self.assertEqual(len(metadata.tables["segments"].foreign_keys), 1)
            output = Path(folder) / "schema.dot"
            if find_spec("eralchemy") is not None:
                visualize_database(output, database=path)
                self.assertIn("context_id", output.read_text())
                self.assertIn(" -- ", output.read_text())
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_implemented_schema_includes_migration_only_tables(self):
        metadata = schema_metadata(schema="implemented")
        self.assertTrue(set(Base.metadata.tables).issubset(metadata.tables))
        self.assertIn("chunk_texts", metadata.tables)
        self.assertIn("core_schema_version", metadata.tables)
        for name, table in Base.metadata.tables.items():
            reflected = metadata.tables[name]
            self.assertEqual(set(table.columns.keys()), set(reflected.columns.keys()))
            expected = {(fk.parent.name, fk.target_fullname) for fk in table.foreign_keys}
            actual = {(fk.parent.name, fk.target_fullname) for fk in reflected.foreign_keys}
            self.assertEqual(expected, actual, name)
