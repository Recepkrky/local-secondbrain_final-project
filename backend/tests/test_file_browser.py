"""Real directory navigation and file preview, with watched-location boundaries."""
import io
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database.main import Chunk, File, initialize_database
from backend.server.files import BrowseError, FileBrowser, TEXT_LIMIT
from backend.server.main import Output, Server, save_watch_paths


class FileBrowserTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()  # macOS: /var is a link to /private/var
        self.root = self.base / "watched"
        self.root.mkdir()
        self.engine = create_engine(f"sqlite:///{self.base / 'test.db'}")
        self.addCleanup(self.engine.dispose)
        initialize_database(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.browser = FileBrowser(self.sessions, [self.root], [])

    def test_real_tree_empty_directories_unindexed_and_hidden_files(self):
        (self.root / "Empty").mkdir()
        nested = self.root / "Project"
        nested.mkdir()
        (nested / "notes.md").write_text("# Real notes\n\n**Strong** text.")
        (self.root / ".coreignore").write_text("*.txt")
        (self.root / "unindexed.txt").write_text("Still visible.")
        homes = self.browser.browse({})
        self.assertEqual(homes["entries"][0]["path"], str(self.root))
        listed = self.browser.browse({"path": str(self.root)})
        self.assertEqual([r["name"] for r in listed["entries"]], ["Empty", "Project", ".coreignore", "unindexed.txt"])
        self.assertEqual(listed["parent"], None)
        child = self.browser.browse({"path": str(nested)})
        self.assertEqual(child["parent"], str(self.root))
        self.assertEqual([c["name"] for c in child["breadcrumbs"]], ["watched", "Project"])
        self.assertEqual(self.browser.browse({"path": str(self.root / "Empty")})["entries"], [])
        preview = self.browser.preview({"path": str(nested / "notes.md")})
        self.assertEqual(preview["kind"], "markdown")
        self.assertIn("**Strong**", preview["text"])

    def test_scope_traversal_symlink_and_individually_tracked_file(self):
        private = self.base / "private.txt"
        private.write_text("Private")
        (self.root / "shortcut").symlink_to(private)
        self.assertFalse(self.browser.browse({"path": str(self.root)})["entries"][0]["available"])
        for path in (private, self.root / ".." / "private.txt", self.root / "shortcut"):
            with self.assertRaises(BrowseError):
                self.browser.preview({"path": str(path)})
        separate = FileBrowser(self.sessions, [], [private])
        self.assertEqual(separate.preview({"path": str(private)})["text"], "Private")
        with self.assertRaises(BrowseError):
            separate.browse({"path": str(self.base)})
        with self.assertRaises(BrowseError):
            self.browser.preview({"path": "/dev/zero"})
        with self.assertRaises(BrowseError):
            self.browser.preview({"path": "../private.txt"})

    def test_text_encoding_truncation_image_pdf_and_unsupported(self):
        for filename, content, kind in (("empty.txt", b"", "text"),
            ("wide.txt", "Hello world".encode("utf-16"), "text"),
            ("image.png", b"\x89PNG\r\n\x1a\n", "image"),
            ("paper.pdf", b"%PDF-1.7", "pdf"),
            ("binary.bin", b"\x00\x01\xff", "unsupported")):
            path = self.root / filename
            path.write_bytes(content)
            self.assertEqual(self.browser.preview({"path": str(path)})["kind"], kind)
        long = self.root / "long.txt"
        long.write_text("a" * (TEXT_LIMIT - 1) + "ğ" * 4)
        result = self.browser.preview({"path": str(long)})
        self.assertTrue(result["truncated"])
        self.assertEqual(result["text"], "a" * (TEXT_LIMIT - 1))

    def test_indexed_document_uses_cached_text_only_for_current_content(self):
        from backend.fileTrack.pipeline import hash_file
        path = self.root / "document.docx"
        path.write_bytes(b"\x00PK\xff")
        with self.sessions.begin() as db:
            file = File(path=str(path), hash=hash_file(path), index_status="indexed")
            db.add(file)
            db.flush()
            chunk = Chunk(file_id=file.id, chunk_index=0)
            db.add(chunk)
            db.flush()
            db.connection().exec_driver_sql("INSERT INTO chunk_texts VALUES (?, ?)", (chunk.id, "Extracted passage"))
        result = self.browser.preview({"path": str(path)})
        self.assertEqual(result["kind"], "extracted")
        self.assertEqual(result["text"], "Extracted passage")
        path.write_bytes(b"\x00changed")
        self.assertEqual(self.browser.preview({"path": str(path)})["kind"], "unsupported")

    def test_paging_filtering_removed_locations_and_rpc(self):
        for i in range(205):
            (self.root / f"file-{i:03}.txt").write_text("hi")
        result = self.browser.browse({"path": str(self.root)})
        self.assertEqual(len(result["entries"]), 200)
        self.assertEqual(result["nextOffset"], 200)
        self.assertEqual(len(self.browser.browse({"path": str(self.root), "offset": 200})["entries"]), 5)
        self.assertEqual(self.browser.browse({"path": str(self.root), "query": "FILE-204"})["total"], 1)
        save_watch_paths(self.sessions, [self.root], [])
        server = Server(Output(io.StringIO()), self.sessions)
        self.addCleanup(server.close)
        self.assertIn("files.browse", server.handlers)
        self.assertEqual(server.handlers["files.browse"]({})["total"], 1)
        self.assertEqual(server.handlers["files.preview"]({"path": str(self.root / 'file-204.txt')})["text"], "hi")
        save_watch_paths(self.sessions, [], [])
        self.assertEqual(server.handlers["files.browse"]({})["total"], 0)
        with self.assertRaises(Exception):
            server.handlers["files.preview"]({"path": str(self.root / 'file-204.txt')})
