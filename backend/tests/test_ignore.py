"""Tests for gitignore-style `.coreignore` / `.gitignore` matching, reconciliation, and RPC."""

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from watchdog.events import (
    DirMovedEvent,
    FileCreatedEvent,
    FileDeletedEvent,
    FileModifiedEvent,
    FileMovedEvent,
)

from backend.database.main import File, initialize_database
from backend.fileTrack.customHandler import customHandler
from backend.fileTrack.ignore import COREIGNORE_NAME, GITIGNORE_NAME, IgnoreMatcher
from backend.fileTrack.main import start_watching
from backend.fileTrack.pipeline import FilePipeline, is_ignore_file, is_supported_file
from backend.server.main import Output, Server, Watcher


class FakeEncoding:
    def __init__(self, text: str) -> None:
        self.offsets: list[tuple[int, int]] = [(0, len(text))] if text.strip() else []

    def __len__(self) -> int:
        return len(self.offsets)


class FakeTokenizer:
    def num_special_tokens_to_add(self, is_pair: bool = False) -> int:
        return 2

    def encode(self, text: str, add_special_tokens: bool = True) -> FakeEncoding:
        return FakeEncoding(text)


class FakeModel:
    max_seq_length: int = 512
    tokenizer = FakeTokenizer()


class FakeEmbeddings:
    """In-memory stand-in for EmbeddingStore so ignore tests do not load BGE or FAISS."""

    def __init__(self) -> None:
        self.model = FakeModel()
        self.records: dict[str, dict[str, Any]] = {}
        self.embed_calls: int = 0

    def load_indexes(self) -> None:
        return None

    def contains(self, file_id: int, digest: str) -> bool:
        return self.records.get(str(file_id), {}).get("hash") == digest

    def embed(self, texts: list[str]) -> tuple[list[list[float]], list[float]]:
        self.embed_calls += 1
        return [[1.0] for _ in texts], [1.0]

    def replace(self, file_id: int, digest: str, chunk_ids: list[int], vectors: Any, file_vector: Any) -> None:
        self.records[str(file_id)] = {"hash": digest, "chunk_ids": list(chunk_ids)}

    def remove(self, file_id: int) -> None:
        self.records.pop(str(file_id), None)

    def persist(self) -> None:
        return None


class IgnoreMatcherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.outer: Path = Path(self.temporary.name).resolve()
        self.root: Path = self.outer / "watched"
        self.root.mkdir()
        self.matcher = IgnoreMatcher(self.root, case_sensitive=True)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def write(self, rel: str, text: str = "content") -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_missing_ignore_files_and_parent_boundary(self) -> None:
        # A .gitignore above the watched root (like this repo ignoring backend/fileTrack/core/)
        # must never exclude files inside the watched root.
        (self.outer / GITIGNORE_NAME).write_text("watched/\n*\n", encoding="utf-8")
        (self.outer / COREIGNORE_NAME).write_text("*\n", encoding="utf-8")
        note = self.write("note.txt")
        self.assertFalse(self.matcher.is_ignored(note))
        self.assertFalse(self.matcher.is_ignored(self.root, is_dir=True))
        self.assertFalse(self.matcher.is_ignored(self.outer / "outside.txt"))

    def test_comments_blanks_escapes_and_trailing_spaces(self) -> None:
        self.write(
            COREIGNORE_NAME,
            "\n# comment line\n   \n\\#hash.txt\n\\!bang.txt\nspaced\\   \ntrailing   \n"
            "star\\*.txt\nq\\?.txt\nbracket\\[1\\].txt\n[z-a]invalid.txt\n",
        )
        self.assertTrue(self.matcher.is_ignored(self.root / "#hash.txt"))
        self.assertTrue(self.matcher.is_ignored(self.root / "!bang.txt"))
        self.assertTrue(self.matcher.is_ignored(self.root / "spaced "))
        self.assertFalse(self.matcher.is_ignored(self.root / "spaced   "))
        self.assertTrue(self.matcher.is_ignored(self.root / "trailing"))
        self.assertFalse(self.matcher.is_ignored(self.root / "trailing   "))
        self.assertTrue(self.matcher.is_ignored(self.root / "star*.txt"))
        self.assertFalse(self.matcher.is_ignored(self.root / "starX.txt"))
        self.assertTrue(self.matcher.is_ignored(self.root / "q?.txt"))
        self.assertFalse(self.matcher.is_ignored(self.root / "qa.txt"))
        self.assertTrue(self.matcher.is_ignored(self.root / "bracket[1].txt"))
        self.assertFalse(self.matcher.is_ignored(self.root / "bracket1.txt"))
        self.assertFalse(self.matcher.is_ignored(self.root / "# comment line"))

    def test_anchoring_and_directory_only_rules(self) -> None:
        self.write(
            COREIGNORE_NAME,
            "*.log\n/root-only.txt\ndocs/draft.md\nassets/\n/build/\n",
        )
        self.assertTrue(self.matcher.is_ignored(self.root / "a.log"))
        self.assertTrue(self.matcher.is_ignored(self.root / "sub/deep/a.log"))
        self.assertTrue(self.matcher.is_ignored(self.root / "root-only.txt"))
        self.assertFalse(self.matcher.is_ignored(self.root / "sub/root-only.txt"))
        self.assertTrue(self.matcher.is_ignored(self.root / "docs/draft.md"))
        self.assertFalse(self.matcher.is_ignored(self.root / "sub/docs/draft.md"))

        # `assets/` matches directories anywhere, not regular files named `assets`.
        self.assertFalse(self.matcher.is_ignored(self.root / "assets", is_dir=False))
        self.assertTrue(self.matcher.is_ignored(self.root / "assets", is_dir=True))
        self.assertTrue(self.matcher.is_ignored(self.root / "assets/photo.png"))
        self.assertTrue(self.matcher.is_ignored(self.root / "nested/assets/photo.png"))

        # `/build/` only matches at root.
        self.assertTrue(self.matcher.is_ignored(self.root / "build/out.txt"))
        self.assertFalse(self.matcher.is_ignored(self.root / "nested/build/out.txt"))

    def test_named_classes_and_symlinked_ignore_files(self):
        outside = self.outer / "outside"
        outside.write_text("*.txt")
        (self.root / GITIGNORE_NAME).symlink_to(outside)
        self.write(COREIGNORE_NAME, "draft[[:digit:]].txt\nimg[![:alpha:]].png\n")
        self.assertFalse(self.matcher.is_ignored(self.root / "notes.txt"))
        self.assertTrue(self.matcher.is_ignored(self.root / "draft3.txt"))
        self.assertFalse(self.matcher.is_ignored(self.root / "draftB.txt"))
        self.assertTrue(self.matcher.is_ignored(self.root / "img7.png"))
        self.assertFalse(self.matcher.is_ignored(self.root / "imgA.png"))

    def test_double_star_and_character_classes(self) -> None:
        self.write(
            COREIGNORE_NAME,
            "**/secret.txt\na/**/b.md\ncache/**\nitem[0-9].txt\npart[!a].txt\n",
        )
        self.assertTrue(self.matcher.is_ignored(self.root / "secret.txt"))
        self.assertTrue(self.matcher.is_ignored(self.root / "x/secret.txt"))
        self.assertTrue(self.matcher.is_ignored(self.root / "x/y/secret.txt"))
        self.assertFalse(self.matcher.is_ignored(self.root / "mysecret.txt"))

        self.assertTrue(self.matcher.is_ignored(self.root / "a/b.md"))
        self.assertTrue(self.matcher.is_ignored(self.root / "a/x/b.md"))
        self.assertTrue(self.matcher.is_ignored(self.root / "a/x/y/b.md"))
        self.assertFalse(self.matcher.is_ignored(self.root / "z/a/b.md"))

        self.assertFalse(self.matcher.is_ignored(self.root / "cache", is_dir=True))
        self.assertTrue(self.matcher.is_ignored(self.root / "cache/one.txt"))
        self.assertTrue(self.matcher.is_ignored(self.root / "cache/sub/two.txt"))

        self.assertTrue(self.matcher.is_ignored(self.root / "item3.txt"))
        self.assertFalse(self.matcher.is_ignored(self.root / "itemx.txt"))
        self.assertTrue(self.matcher.is_ignored(self.root / "partb.txt"))
        self.assertFalse(self.matcher.is_ignored(self.root / "parta.txt"))

    def test_negation_parent_directory_rule_and_precedence(self) -> None:
        self.write(
            GITIGNORE_NAME,
            "*.tmp.md\ngit-ignored.txt\nshared-dir/\n",
        )
        self.write(
            COREIGNORE_NAME,
            "!git-ignored.txt\n!shared-dir/\nassets/\n!assets/keep.png\ndrafts/*\n!drafts/final.md\n*.png\n",
        )
        self.write("nested/.coreignore", "!diagram.png\n")

        # .coreignore overrides .gitignore in the same directory.
        self.assertFalse(self.matcher.is_ignored(self.root / "git-ignored.txt"))
        self.assertFalse(self.matcher.is_ignored(self.root / "shared-dir/readme.md"))

        # Re-including inside an excluded directory is not allowed in gitignore(5).
        self.assertTrue(self.matcher.is_ignored(self.root / "assets/keep.png"))
        # Re-including inside `drafts/*` works because `drafts` itself is not excluded.
        self.assertTrue(self.matcher.is_ignored(self.root / "drafts/wip.md"))
        self.assertFalse(self.matcher.is_ignored(self.root / "drafts/final.md"))

        # Nested .coreignore overrides parent *.png.
        self.assertTrue(self.matcher.is_ignored(self.root / "photo.png"))
        self.assertTrue(self.matcher.is_ignored(self.root / "nested/other.png"))
        self.assertFalse(self.matcher.is_ignored(self.root / "nested/diagram.png"))

    def test_case_sensitivity_and_default_exclusions(self) -> None:
        self.write(COREIGNORE_NAME, "*.pdf\n!*\n!.git/\n!node_modules/\n")
        insensitive = IgnoreMatcher(self.root, case_sensitive=False)
        self.assertFalse(insensitive.is_ignored(self.root / "REPORT.PDF"))

        self.write(COREIGNORE_NAME, "*.pdf\n")
        self.assertTrue(insensitive.is_ignored(self.root / "REPORT.PDF"))
        self.assertFalse(self.matcher.is_ignored(self.root / "REPORT.PDF"))

        # Default exclusions are always enforced even with `!*`.
        self.write(COREIGNORE_NAME, "!*\n!.hidden.txt\n!.git/info.txt\n!node_modules/a.md\n")
        for blocked in (".coreignore", ".gitignore", ".hidden.txt", ".git/info.txt",
                        "node_modules/a.md", "notes.tmp.txt", "raw.bin"):
            self.assertFalse(is_supported_file(self.root / blocked, ignore=self.matcher), blocked)

    def test_is_ignore_file_and_cache_refresh(self) -> None:
        self.assertTrue(is_ignore_file(self.root / COREIGNORE_NAME, self.root))
        self.assertTrue(is_ignore_file(self.root / "sub" / GITIGNORE_NAME, self.root))
        self.assertFalse(is_ignore_file(self.root / "node_modules/pkg" / GITIGNORE_NAME, self.root))
        self.assertFalse(is_ignore_file(self.root / ".git" / GITIGNORE_NAME, self.root))
        self.assertFalse(is_ignore_file(self.outer / COREIGNORE_NAME, self.root))
        self.assertFalse(is_ignore_file(self.root / "note.txt", self.root))

        target = self.write("note.txt")
        self.assertFalse(self.matcher.is_ignored(target))
        ignore_file = self.write(COREIGNORE_NAME, "note.txt\n")
        self.assertTrue(self.matcher.is_ignored(target))
        ignore_file.unlink()
        self.assertFalse(self.matcher.is_ignored(target))


class IgnorePipelineAndServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.base: Path = Path(self.temporary.name).resolve()
        self.watch: Path = self.base / "watch"
        self.watch.mkdir()
        self.engine = create_engine(f"sqlite:///{self.base / 'test.db'}")
        initialize_database(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.embeddings = FakeEmbeddings()
        self.pipeline = FilePipeline(
            self.embeddings, self.sessions, stable_seconds=0, watch_root=self.watch,
        )

    def tearDown(self) -> None:
        self.engine.dispose()
        self.temporary.cleanup()

    def write(self, rel: str, text: str = "hello world") -> Path:
        path = self.watch / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def indexed_rel_paths(self) -> list[str]:
        with self.sessions() as db:
            rows = list(db.scalars(select(File)))
            self.assertTrue(all(row.index_status == "indexed" for row in rows),
                            [(row.path, row.index_status, row.last_error) for row in rows])
            return sorted(Path(row.path).relative_to(self.watch).as_posix() for row in rows)

    def test_iter_watch_files_prunes_ignored_directories(self) -> None:
        self.write(COREIGNORE_NAME, "assets/\n")
        self.write("keep.txt")
        self.write("assets/heavy.txt")
        visited: list[str] = []
        real_walk = os.walk

        def tracking_walk(top: Path) -> Any:
            for current, dirnames, filenames in real_walk(top):
                visited.append(Path(current).name)
                yield current, dirnames, filenames

        with patch("backend.fileTrack.pipeline.os.walk", side_effect=tracking_walk):
            found = self.pipeline.iter_watch_files(self.watch)

        self.assertEqual([p.name for p in found], ["keep.txt"])
        self.assertNotIn("assets", visited)

    def test_reconcile_on_ignore_edit_atomic_save_delete_and_moves(self) -> None:
        keep = self.write("keep.txt", "keep text")
        secret = self.write("secret.txt", "secret text")
        asset = self.write("assets/pic.txt", "asset text")
        for path in (keep, secret, asset):
            self.assertEqual(self.pipeline.process(path)["status"], "indexed")
        self.assertEqual(self.indexed_rel_paths(), ["assets/pic.txt", "keep.txt", "secret.txt"])

        events: list[dict[str, Any]] = []
        handler = customHandler(buffer_seconds=10, pipeline=self.pipeline, on_result=events.append)
        try:
            # Adding .coreignore via atomic rename removes matching files from index, not disk.
            tmp = self.write(".coreignore.tmp", "secret.txt\nassets/\n")
            ignore_file = self.watch / COREIGNORE_NAME
            tmp.rename(ignore_file)
            handler.dispatch(FileMovedEvent(str(tmp), str(ignore_file)))
            embeds_before = self.embeddings.embed_calls
            handler.flush()

            self.assertEqual(self.indexed_rel_paths(), ["keep.txt"])
            self.assertEqual(len(self.embeddings.records), 1)
            self.assertEqual(self.embeddings.embed_calls, embeds_before)
            self.assertTrue(secret.exists() and asset.exists())
            self.assertEqual(sorted(Path(e["path"]).name for e in events if e["status"] == "deleted"),
                             ["pic.txt", "secret.txt"])

            # New files matching .coreignore are skipped completely.
            ignored_new = self.write("assets/new.txt", "ignored")
            handler.dispatch(FileCreatedEvent(str(ignored_new)))
            self.assertEqual(handler.buffer, [])
            self.assertEqual(self.pipeline.process(ignored_new)["status"], "ignored")

            # Moving a tracked file into an ignored directory deletes its index entry.
            moved_in = self.watch / "assets/keep.txt"
            keep.rename(moved_in)
            handler.dispatch(FileMovedEvent(str(keep), str(moved_in)))
            handler.flush()
            self.assertEqual(self.indexed_rel_paths(), [])

            # Moving a file out of an ignored directory indexes it.
            moved_in.rename(keep)
            handler.dispatch(FileMovedEvent(str(moved_in), str(keep)))
            handler.flush()
            self.assertEqual(self.indexed_rel_paths(), ["keep.txt"])

            # Deleting .coreignore re-indexes previously ignored files.
            ignore_file.unlink()
            handler.dispatch(FileDeletedEvent(str(ignore_file)))
            handler.flush()
            self.assertEqual(self.indexed_rel_paths(),
                             ["assets/new.txt", "assets/pic.txt", "keep.txt", "secret.txt"])

            # Renaming a directory into / out of an ignored name updates the index.
            ignore_file.write_text("private/\n", encoding="utf-8")
            self.pipeline.ignore.clear()
            docs = self.watch / "docs"
            doc = self.write("docs/plan.txt", "plan")
            self.pipeline.process(doc)
            private = self.watch / "private"
            docs.rename(private)
            handler.dispatch(DirMovedEvent(str(docs), str(private)))
            handler.flush()
            self.assertNotIn("docs/plan.txt", self.indexed_rel_paths())
            self.assertNotIn("private/plan.txt", self.indexed_rel_paths())

            private.rename(docs)
            handler.dispatch(DirMovedEvent(str(private), str(docs)))
            handler.flush()
            self.assertIn("docs/plan.txt", self.indexed_rel_paths())

            # Ignore files inside node_modules do not schedule reconciliation.
            nm_ignore = self.write("node_modules/pkg/.gitignore", "*.txt\n")
            handler.dispatch(FileModifiedEvent(str(nm_ignore)))
            self.assertFalse(handler._ignore_dirty)
        finally:
            handler.close()

    def test_start_watching_reconciles_offline_ignore_changes(self) -> None:
        keep = self.write("keep.txt", "keep")
        dropped = self.write("dropped.txt", "drop")
        self.pipeline.process(keep)
        self.pipeline.process(dropped)
        # Added while the watcher was not running.
        self.write(COREIGNORE_NAME, "dropped.txt\n")
        self.write("added.txt", "added")

        pipeline = FilePipeline(self.embeddings, self.sessions, stable_seconds=0)
        handler = customHandler(buffer_seconds=10, pipeline=pipeline, on_result=lambda _: None)
        observer = start_watching(self.watch, handler)
        try:
            handler.flush()
        finally:
            observer.stop()
            observer.join()
            handler.close()

        self.assertEqual(self.indexed_rel_paths(), ["added.txt", "keep.txt"])
        self.assertTrue(dropped.exists())

    def test_server_ignore_rpc_methods(self) -> None:
        stream = io.StringIO()
        server = Server(Output(stream), self.sessions, search_engine=None)
        self.addCleanup(server.close)

        def call(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
            req: dict[str, Any] = {"id": 1, "method": method}
            if params is not None:
                req["params"] = params
            future = server.handle_line(json.dumps(req))
            assert future is not None
            future.result(timeout=10)
            return json.loads(stream.getvalue().splitlines()[-1])

        # Unavailable when watcher is off.
        self.assertEqual(call("files.ignore.get")["error"]["code"], "unavailable")
        self.assertEqual(call("files.ignore.set", {"content": "*.png"})["error"]["code"], "unavailable")

        keep = self.write("keep.txt", "keep")
        secret = self.write("secret.txt", "secret")
        self.pipeline.process(keep)
        self.pipeline.process(secret)

        server.watcher = Watcher(self.watch, self.pipeline, server.on_file_result)
        self.addCleanup(server.watcher.handler.close)

        # Validation.
        self.assertEqual(call("files.ignore.set", {"content": 123})["error"]["code"], "invalid_params")

        # Initial empty state.
        initial = call("files.ignore.get")["result"]
        self.assertEqual(initial["exists"], False)
        self.assertEqual(initial["content"], "")
        self.assertEqual(initial["gitignore"]["exists"], False)
        self.assertIn("node_modules", initial["defaults"])

        # Saving removes secret.txt immediately and emits file.event.
        saved = call("files.ignore.set", {"content": "secret.txt"})["result"]
        self.assertTrue(saved["exists"])
        self.assertEqual(saved["content"], "secret.txt\n")
        self.assertEqual((saved["removed"], saved["queued"]), (1, 0))
        self.assertEqual(self.indexed_rel_paths(), ["keep.txt"])
        self.assertTrue(secret.exists())
        messages = [json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertTrue(any(m.get("event") == "file.event" and m["data"]["status"] == "deleted"
                            and m["data"]["path"] == str(secret) for m in messages))

        conflict = call("files.ignore.set", {"content": "*.png", "previous": ""})
        self.assertEqual(conflict["error"]["code"], "invalid_params")
        self.assertEqual(call("files.ignore.get")["result"]["content"], "secret.txt\n")

        # Clearing removes .coreignore and queues secret.txt for background indexing.
        cleared = call("files.ignore.set", {"content": ""})["result"]
        self.assertFalse(cleared["exists"])
        self.assertFalse((self.watch / COREIGNORE_NAME).exists())
        self.assertEqual((cleared["removed"], cleared["queued"]), (0, 1))
        server.watcher.handler.flush()
        self.assertEqual(self.indexed_rel_paths(), ["keep.txt", "secret.txt"])


if __name__ == "__main__":
    unittest.main()
