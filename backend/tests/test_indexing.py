"""Integration tests use local BGE, temporary SQLite, and real FAISS indexes."""

import tempfile
import unittest
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from typing import Any
from unittest.mock import patch

import faiss
import numpy as np
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import sessionmaker
from watchdog.events import DirDeletedEvent, FileCreatedEvent, FileDeletedEvent, FileModifiedEvent, FileMovedEvent
from watchdog.observers import Observer

from backend.database.main import Chunk, File, Link, initialize_database
from backend.embedding.main import EmbeddingStore, chunk_text, load_model
from backend.embedding.search import SearchEngine
from backend.fileTrack.customHandler import customHandler
from backend.fileTrack.pipeline import FilePipeline, extract_text, hash_file, is_supported_file, wait_for_stable_file


class IndexingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.model = load_model()

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        # The pipeline stores resolved paths; on macOS /var is a symlink to /private/var.
        self.root: Path = Path(self.temporary.name).resolve()
        self.engine = create_engine(f"sqlite:///{self.root / 'test.db'}")
        self.sessions = sessionmaker(bind=self.engine)
        self.store: EmbeddingStore = EmbeddingStore(self.root / 'indexes', self.model)
        self.pipeline: FilePipeline = FilePipeline(self.store, self.sessions, stable_seconds=0)

    def tearDown(self) -> None:
        self.engine.dispose()
        self.temporary.cleanup()

    def document(self, name: str = 'document.txt', text: str = 'Docker containers package applications.') -> Path:
        path: Path = self.root / name
        path.write_text(text, encoding='utf-8')
        return path

    def indexed_paths(self) -> list[str]:
        with self.sessions() as db:
            return list(db.scalars(select(File.path).order_by(File.id)))

    def skip_unless_case_insensitive(self) -> None:
        probe: Path = self.document('CaseProbe.txt')
        insensitive: bool = (self.root / 'caseprobe.txt').exists()
        probe.unlink()
        if not insensitive:
            self.skipTest('needs a case-insensitive file system (the macOS default)')

    def test_linking_reuses_vectors_checks_versions_and_keeps_user_decisions(self):
        from backend.AI import background
        from backend.database.main import LinkRequest
        from backend.server.jobs import Job
        from unittest.mock import Mock
        a = self.document("a.txt", "Docker containers package applications.")
        b = self.document("b.txt", "Docker containers package applications and dependencies.")
        source = self.pipeline.process(a)["file_id"]
        self.pipeline.process(b)
        search = SearchEngine(self.store, self.sessions)
        job = Job("test", 2, None, 0)
        digest = hash_file(a)
        answer = background.Validation(candidate=1, explanation="Both describe application packaging",
                                       source_quote="Docker containers", target_quote="Docker containers")
        def changed(*args, **kwargs):
            b.write_text("Changed")
            return answer
        with patch.object(self.store, "embed_query", side_effect=AssertionError("No re-embedding")):
            self.assertFalse(background.link(job,self.sessions,search,source,digest,changed))
            self.document("b.txt", "Docker containers package applications and dependencies.")
            self.assertTrue(background.link(job,self.sessions,search,source,digest,Mock(return_value=answer)))
        with self.sessions.begin() as db:
            edge = db.scalar(select(Link))
            self.assertEqual(edge.target_hash, hash_file(b))
            self.assertIsNone(db.get(LinkRequest, source))
            params = dict(source=edge.source_id, target=edge.target_id, versions=[edge.source_hash, edge.target_hash])
            edge.decision = "rejected"
        from backend.server.main import Server, RequestError
        server = Server(None, self.sessions, search)
        self.addCleanup(server.close)
        passages = server.link_passages(params)["passages"]
        self.assertEqual(passages, [a.read_text(), b.read_text()])
        a.write_text("Docker containers package applications for Linux.")
        with self.assertRaises(RequestError):
            server.link_passages(params)
        self.pipeline.process(a)
        background.link(job,self.sessions,search,source,hash_file(a),Mock(side_effect=AssertionError()))
        with self.sessions() as db:
            self.assertEqual(db.scalar(select(Link)).decision, "rejected")

    def test_txt_pipeline_ids_hashes_reload_and_no_stored_text(self) -> None:
        path: Path = self.document(text='Docker containers package applications. ' * 100)
        result: dict[str, Any] = self.pipeline.process(path)
        self.assertEqual(result['status'], 'indexed', result)
        with self.sessions() as db:
            file: File = db.get(File, result['file_id'])
            self.assertEqual(file.hash, hash_file(path))
            self.assertEqual(file.index_status, 'indexed')
            chunks: list[Chunk] = list(db.scalars(select(Chunk).order_by(Chunk.chunk_index)))
            self.assertEqual([c.chunk_index for c in chunks], list(range(result['chunks'])))
            self.assertEqual([c.id for c in chunks], faiss.vector_to_array(self.store.chunk_index.id_map).tolist())
            self.assertEqual(list(db.scalars(select(Link))), [])
        self.assertEqual({c['name'] for c in inspect(self.engine).get_columns('chunks')},
                         {'id', 'file_id', 'chunk_index', 'page', 'heading', 'section_index', 'start_char', 'end_char'})
        self.assertNotIn('content', result)
        reloaded: EmbeddingStore = EmbeddingStore(self.root / 'indexes', self.model)
        self.assertTrue(reloaded.contains(result['file_id'], hash_file(path)))
        self.assertEqual(reloaded.chunk_index.ntotal, result['chunks'])
        self.assertAlmostEqual(float(np.linalg.norm(reloaded.file_index.reconstruct(result['file_id']))), 1, places=5)
        self.assertEqual(self.pipeline.process(path)['status'], 'unchanged')

    def test_bge_token_budget_overlap_and_unicode(self) -> None:
        text: str = ('İstanbul café Docker orchestration. ' * 170) + ' finalword'
        chunks: list[str] = chunk_text(text, self.model, max_tokens=64, overlap=12)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(chunks[-1].endswith('finalword'))
        for chunk in chunks:
            self.assertIn(chunk, text)
            self.assertLessEqual(len(self.model.tokenizer.encode(chunk)), 66)
        self.assertEqual(chunk_text(' \n ', self.model), [])

    def test_filter_supported_temporary_and_excluded_files(self) -> None:
        for name in ('report.txt', 'report.PDF', 'notes.md', 'notes.docx', 'scan.png'):
            self.assertTrue(is_supported_file(self.root / name))
        for name in ('report.doc', '.report.txt', '~$report.pdf', 'report.tmp.txt', 'report.txt~'):
            self.assertFalse(is_supported_file(self.root / name), name)
        excluded: Path = self.root / 'private'
        self.assertFalse(is_supported_file(excluded / 'report.txt', (excluded,)))
        self.assertEqual(self.pipeline.process(self.root / 'unsupported.doc')['status'], 'ignored')

    def test_pdf_extraction_and_indexing(self) -> None:
        path: Path = self.root / 'document.pdf'
        writer: PdfWriter = PdfWriter()
        page = writer.add_blank_page(width=300, height=300)
        font: DictionaryObject = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
                                                  NameObject('/Subtype'): NameObject('/Type1'),
                                                  NameObject('/BaseFont'): NameObject('/Helvetica')})
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject({
            NameObject('/F1'): writer._add_object(font)})})
        stream: DecodedStreamObject = DecodedStreamObject()
        stream.set_data(b'BT /F1 12 Tf 20 100 Td (Docker containers package applications.) Tj ET')
        page[NameObject('/Contents')] = writer._add_object(stream)
        writer.write(path)
        self.assertIn('Docker', extract_text(path))
        self.assertEqual(self.pipeline.process(path)['status'], 'indexed')

    def test_changed_file_is_discarded_then_retried(self) -> None:
        path: Path = self.document()
        embed = self.store.embed
        def change_during_embedding(chunks: list[str]) -> Any:
            result = embed(chunks)
            path.write_text('Changed content about Kubernetes.')
            return result
        with patch.object(self.store, 'embed', side_effect=change_during_embedding):
            result = self.pipeline.process(path)
        self.assertEqual(result['status'], 'retry', result)
        self.assertEqual(self.store.chunk_index.ntotal, 0)
        with self.sessions() as db:
            file: File = db.scalar(select(File))
            self.assertEqual(file.index_status, 'pending')
            self.assertEqual(list(db.scalars(select(Chunk))), [])
        self.assertEqual(self.pipeline.process(path)['status'], 'indexed')

    def test_deleted_during_embedding_leaves_no_metadata_or_vectors(self) -> None:
        path: Path = self.document()
        embed = self.store.embed
        def delete_during_embedding(chunks: list[str]) -> Any:
            result = embed(chunks)
            path.unlink()
            return result
        with patch.object(self.store, 'embed', side_effect=delete_during_embedding):
            result = self.pipeline.process(path)
        self.assertEqual(result['status'], 'deleted')
        with self.sessions() as db:
            self.assertEqual(list(db.scalars(select(File))), [])
        self.assertEqual(self.store.file_index.ntotal, 0)

    def test_reindex_and_delete_use_correct_ids(self) -> None:
        first: Path = self.document('first.txt')
        first_id: int = self.pipeline.process(first)['file_id']
        second: Path = self.document('second.txt', 'Docker packages application dependencies in containers.')
        self.pipeline.process(second)
        first.write_text('Docker and Kubernetes deployment configuration.')
        self.assertEqual(self.pipeline.process(first)['file_id'], first_id)
        self.assertEqual(self.store.file_index.ntotal, 2)
        first.unlink()
        self.pipeline.remove(first)
        with self.sessions() as db:
            self.assertIsNone(db.get(File, first_id))
        self.assertEqual(self.store.file_index.ntotal, 1)

    def test_failed_save_keeps_old_snapshot_and_file_failed(self) -> None:
        first: Path = self.document('first.txt')
        first_id: int = self.pipeline.process(first)['file_id']
        pointer: str = (self.root / 'indexes/current.json').read_text()
        second: Path = self.document('second.txt')
        with patch('backend.embedding.main.faiss.write_index', side_effect=OSError('Disk full')):
            result = self.pipeline.process(second)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual((self.root / 'indexes/current.json').read_text(), pointer)
        self.assertTrue(self.store.contains(first_id, hash_file(first)))
        with self.sessions() as db:
            file: File = db.scalar(select(File).where(File.path == str(second)))
            self.assertEqual(file.index_status, 'failed')
        self.assertIn(second, self.pipeline.recover())

    def test_handler_dedup_rename_and_retry(self) -> None:
        path: Path = self.document()
        handler: customHandler = customHandler(buffer_seconds=10, pipeline=self.pipeline)
        handler.dispatch(FileCreatedEvent(str(path)))
        handler.dispatch(FileModifiedEvent(str(path)))
        handler.dispatch(FileModifiedEvent(str(path)))
        self.assertEqual(len(handler.flush()), 1)
        temp: Path = self.root / 'save.tmp'
        temp.write_text('Atomic save content')
        destination: Path = self.root / 'saved.txt'
        temp.rename(destination)
        handler.dispatch(FileMovedEvent(str(temp), str(destination)))
        self.assertEqual(handler.flush()[0]['status'], 'indexed')
        with patch.object(self.pipeline, 'process', return_value={'status': 'retry'}):
            handler.on_created(FileCreatedEvent(str(path)))
        self.assertEqual(len(handler.buffer), 1)
        handler.close()

    def test_wait_for_writer_and_schema_migration(self) -> None:
        path: Path = self.document()
        def write_more() -> None:
            sleep(0.05)
            path.write_text('Finished writing')
        thread: Thread = Thread(target=write_more)
        thread.start()
        started: float = monotonic()
        wait_for_stable_file(path, quiet_seconds=0.15, timeout=2)
        thread.join()
        self.assertGreaterEqual(monotonic() - started, 0.2)
        old_engine = create_engine('sqlite:///:memory:')
        with old_engine.begin() as db:
            db.exec_driver_sql('CREATE TABLE files (id INTEGER PRIMARY KEY, path VARCHAR UNIQUE NOT NULL, hash VARCHAR NOT NULL)')
            db.exec_driver_sql("INSERT INTO files VALUES (1, '/existing.txt', 'oldhash')")
        initialize_database(old_engine)
        with old_engine.connect() as db:
            self.assertEqual(db.exec_driver_sql('SELECT path, index_status FROM files').one(),
                             ('/existing.txt', 'pending'))
        old_engine.dispose()

    def test_files_not_changed_recently_are_not_waited_for(self) -> None:
        path: Path = self.document()
        changed: float = path.stat().st_ctime
        pipeline: FilePipeline = FilePipeline(self.store, self.sessions, stable_seconds=2)
        started: float = monotonic()
        with patch('backend.fileTrack.pipeline.time', return_value=changed + 60):
            self.assertEqual(pipeline.process(path)['status'], 'indexed')
        self.assertLess(monotonic() - started, 1.5)
        path.write_text('Freshly written content about Kubernetes.')
        started = monotonic()
        wait_for_stable_file(path, quiet_seconds=0.5)
        self.assertGreaterEqual(monotonic() - started, 0.4)

    def test_crash_recovery_requeues_incomplete_chunk_metadata(self) -> None:
        path: Path = self.document()
        file_id: int = self.pipeline.process(path)['file_id']
        with self.sessions.begin() as db:
            db.get(File, file_id).index_status = 'processing'
        self.assertIn(path, self.pipeline.recover())
        self.assertEqual(self.store.file_index.ntotal, 0)
        self.assertEqual(self.pipeline.process(path)['status'], 'indexed')

    def test_file_change_during_persistence_discards_saved_vectors(self) -> None:
        path: Path = self.document()
        persist = self.store.persist
        def change_after_save() -> None:
            persist()
            path.write_text('Updated after saving the index')
        with patch.object(self.store, 'persist', side_effect=change_after_save):
            result = self.pipeline.process(path)
        self.assertEqual(result['status'], 'retry')
        self.assertEqual(self.store.file_index.ntotal, 0)
        self.assertEqual(self.pipeline.process(path)['status'], 'indexed')

    def test_real_watchdog_creation_and_quiet_debounce(self) -> None:
        watch_dir: Path = self.root / 'dump'
        watch_dir.mkdir()
        processed: Event = Event()
        handler: customHandler = customHandler(buffer_seconds=0.1, pipeline=self.pipeline)
        observer = Observer()
        observer.schedule(handler, str(watch_dir))
        original = self.pipeline.process
        results: list[dict[str, Any]] = []
        def record(path: Path) -> dict[str, Any]:
            result: dict[str, Any] = original(path)
            results.append(result)
            processed.set()
            return result
        observer.start()
        try:
            with patch.object(self.pipeline, 'process', side_effect=record):
                path: Path = watch_dir / 'live.txt'
                path.write_text('Docker')
                sleep(0.06)
                path.write_text('Docker containers package applications')
                self.assertFalse(processed.wait(0.02))
                self.assertTrue(processed.wait(5))
                self.assertEqual(len(results), 1)
                self.assertEqual(results[0]['status'], 'indexed')
        finally:
            observer.stop()
            observer.join()
            handler.close()


    def test_markdown_metadata_and_search_from_both_indexes(self) -> None:
        path = self.document("guide.md", "# Guide\n## Containers\nDocker containers package application dependencies.\n## Plants\nPlants use sunlight and water for photosynthesis.")
        result = self.pipeline.process(path)
        self.assertEqual(result["status"], "indexed", result)
        with self.sessions() as db:
            rows = list(db.scalars(select(Chunk).where(Chunk.file_id == result["file_id"]).order_by(Chunk.chunk_index)))
            self.assertEqual([row.heading for row in rows], ["Guide", "Containers", "Plants"])
            self.assertTrue(all(row.section_index is not None and row.start_char is not None for row in rows))
        searcher = SearchEngine(self.store, self.sessions)
        chunks = searcher.search("How do Docker containers package dependencies?", k=1)
        self.assertEqual(len(chunks), 1, searcher.warnings)
        self.assertEqual(chunks[0].heading, "Containers")
        self.assertIn("Docker", chunks[0].text)
        self.assertIn("Containers", chunks[0].location)
        files = searcher.search("Docker application containers", k=1, mode="files")
        self.assertEqual(files[0].file_id, result["file_id"])
        self.assertEqual(files[0].heading, "Containers")

    def test_pdf_page_metadata_and_exact_retrieved_passage(self) -> None:
        import pymupdf
        path = self.root / "pages.pdf"
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((40, 60), "Plants need sunlight and water for photosynthesis.")
            pdf.new_page().insert_text((40, 60), "Docker containers package application dependencies.")
            pdf.save(path)
        result = self.pipeline.process(path)
        self.assertEqual(result["status"], "indexed", result)
        hits = SearchEngine(self.store, self.sessions).search("Docker containers package dependencies", k=1)
        self.assertEqual(hits[0].page, 2)
        self.assertIn("Docker", hits[0].text)
        self.assertIn("p.2", hits[0].location)

    def test_search_ignores_changed_or_deleted_sources(self) -> None:
        path = self.document()
        self.pipeline.process(path)
        searcher = SearchEngine(self.store, self.sessions)
        path.write_text("Different source text")
        self.assertEqual(searcher.search("Docker"), [])
        self.assertTrue(searcher.warnings)
        path.unlink()
        self.assertEqual(searcher.search("Docker", mode="files"), [])

    def test_search_preserves_file_ranking_and_returns_distinct_files(self) -> None:
        docker = self.document("docker.txt", "Docker containers package application dependencies.")
        plants = self.document("plants.txt", "Plants need water and sunlight for photosynthesis.")
        docker_id = self.pipeline.process(docker)["file_id"]
        self.pipeline.process(plants)
        hits = SearchEngine(self.store, self.sessions).search("Docker application containers", k=2, mode="files")
        self.assertEqual(hits[0].file_id, docker_id)
        self.assertEqual(len({hit.file_id for hit in hits}), 2)

    def test_move_preserves_ids_vectors_and_links(self) -> None:
        source = self.document()
        file_id = self.pipeline.process(source)["file_id"]
        with self.sessions.begin() as db:
            db.add(Link(source_id=file_id, target_id=file_id))
            old_chunk_ids = list(db.scalars(select(Chunk.id).where(Chunk.file_id == file_id)))
        old_vector = self.store.file_index.reconstruct(file_id).copy()
        pointer = (self.store.index_dir / "current.json").read_text()
        destination = source.with_name("renamed.txt")
        source.rename(destination)
        with patch.object(self.store, "embed", side_effect=AssertionError("Move must not re-embed")):
            result = self.pipeline.move(source, destination)
        self.assertEqual(result["status"], "moved", result)
        self.assertEqual(result["file_id"], file_id)
        self.assertEqual((self.store.index_dir / "current.json").read_text(), pointer)
        np.testing.assert_array_equal(old_vector, self.store.file_index.reconstruct(file_id))
        with self.sessions() as db:
            self.assertEqual(db.get(File, file_id).path, str(destination))
            self.assertEqual(list(db.scalars(select(Chunk.id).where(Chunk.file_id == file_id))), old_chunk_ids)
            self.assertEqual(len(list(db.scalars(select(Link)))), 1)
        hits = SearchEngine(self.store, self.sessions).search("Docker", 1)
        self.assertEqual(hits[0].path, str(destination))

    def test_keyword_rows_follow_the_chunks_and_hybrid_search_finds_exact_terms(self) -> None:
        from backend.embedding import fulltext
        if not fulltext.AVAILABLE:
            self.skipTest("SQLite older than 3.43: vector search only")
        course = self.document("rules.txt", "Course BLM3120 term project rules and grading.")
        other = self.document("cooking.txt", "Recipes for soup, bread and a simple salad.")
        course_id = self.pipeline.process(course)["file_id"]
        self.pipeline.process(other)
        with self.sessions() as db:
            chunk_ids = set(db.scalars(select(Chunk.id).where(Chunk.file_id == course_id)))
            self.assertTrue(chunk_ids <= fulltext.indexed_ids(db))
            words, trigrams = fulltext.keyword_ranks(db, "BLM3120")
        self.assertEqual(set(words), chunk_ids)
        # An exact course code: the hybrid search puts its file first, with a cosine score.
        hits = SearchEngine(self.store, self.sessions).search("BLM3120", 2)
        self.assertEqual(hits[0].file_id, course_id)
        self.assertTrue(-1.0 <= hits[0].score <= 1.0)
        # Deleting the file drops its keyword rows.
        course.unlink()
        self.pipeline.remove(course)
        with self.sessions() as db:
            self.assertFalse(chunk_ids & fulltext.indexed_ids(db))

    def test_linked_returns_a_passage_from_a_neighbour_of_the_hits(self) -> None:
        found = self.pipeline.process(self.document("rag.txt", "Retrieval augmented generation design notes."))["file_id"]
        near = self.document("faiss.txt", "FAISS stores the vectors of every chunk.")
        near_id = self.pipeline.process(near)["file_id"]
        self.pipeline.process(self.document("soup.txt", "Recipes for soup and bread."))
        engine = SearchEngine(self.store, self.sessions)
        hits = engine.search("Retrieval augmented generation design", 1)
        self.assertEqual([hit.file_id for hit in hits], [found])
        self.assertIsNone(engine.linked("Where are vectors stored?", hits))  # no links yet
        with self.sessions.begin() as db:
            # The hit can be on either side of the link.
            db.add(Link(source_id=near_id, target_id=found, decision="suggested",
                        source_hash=db.get(File, near_id).hash, target_hash=db.get(File, found).hash))
        extra = engine.linked("Where are vectors stored?", hits)
        self.assertEqual((extra.file_id, extra.text), (near_id, near.read_text()))
        self.assertIsNone(engine.linked("Where are vectors stored?", [*hits, extra]))  # already a result
        for change in ({"decision": "rejected"}, {"decision": "suggested", "source_hash": "old"}):
            with self.sessions.begin() as db:
                for name, value in change.items():
                    setattr(db.scalar(select(Link)), name, value)
            self.assertIsNone(engine.linked("Where are vectors stored?", hits))
        with self.sessions.begin() as db:
            db.scalar(select(Link)).decision = "accepted"  # the user's link holds for later versions
        self.assertEqual(engine.linked("Where are vectors stored?", hits).file_id, near_id)
        near.write_text("Changed on disk.", encoding="utf-8")
        self.assertIsNone(engine.linked("Where are vectors stored?", hits))

    def test_read_chunk_uses_the_stored_text_without_reading_the_file(self) -> None:
        path = self.document("scan.txt", "Scanned book page about photosynthesis.")
        file_id = self.pipeline.process(path)["file_id"]
        search = SearchEngine(self.store, self.sessions)
        with self.sessions() as db:
            file = db.get(File, file_id)
            chunk = db.scalar(select(Chunk).where(Chunk.file_id == file_id))
        with patch("backend.embedding.search.read_document", side_effect=AssertionError("re-read")):
            self.assertIn("photosynthesis", search._read_chunk(file, chunk, {}))  # link validation path
        path.write_text("Changed on disk.", encoding="utf-8")
        self.assertIsNone(search._read_chunk(file, chunk, {}))  # changed file: not shown

    def test_keyword_backfill_fills_files_indexed_before_the_tables(self) -> None:
        from backend.embedding import fulltext
        if not fulltext.AVAILABLE:
            self.skipTest("SQLite older than 3.43: vector search only")
        path = self.document("notes.txt", "Algoritması anlatılan ders notları.")
        file_id = self.pipeline.process(path)["file_id"]
        with self.sessions.begin() as db:
            ids = list(db.scalars(select(Chunk.id).where(Chunk.file_id == file_id)))
            fulltext.remove(db, ids)
        self.assertEqual(self.pipeline.backfill_fulltext(), 1)
        with self.sessions() as db:
            self.assertEqual(set(ids), fulltext.indexed_ids(db))
            # Trigram prefixes match the suffixed Turkish form.
            self.assertEqual(fulltext.keyword_ranks(db, "algoritma")[1], ids)
        self.assertEqual(self.pipeline.backfill_fulltext(), 0)  # nothing left

    def test_large_scan_runs_in_batches_and_lists_queued_files_as_pending(self) -> None:
        paths = [self.document(f"note{i}.txt", f"Note {i} about containers.") for i in range(4)]
        results: list[dict[str, Any]] = []
        handler = customHandler(buffer_seconds=10, pipeline=self.pipeline, on_result=results.append)

        def statuses() -> list[str]:
            with self.sessions() as db:
                return sorted(db.scalars(select(File.index_status)))

        # One file per batch; the continuation timer must not fire during the test.
        with patch("backend.fileTrack.customHandler.BATCH_SECONDS", 0), \
                patch("backend.fileTrack.customHandler.BATCH_GAP", 60):
            try:
                for path in paths:
                    handler.dispatch(FileCreatedEvent(str(path)))
                data = handler.flush()
                self.assertEqual([item["status"] for item in data], ["indexed"])
                self.assertEqual([item["count"] for item in results if item["status"] == "queued"], [4])
                self.assertEqual(statuses(), ["indexed", "pending", "pending", "pending"])
                self.assertEqual(len(handler.buffer), 3)
                # Between batches the processing lock is free (adding a location does not wait).
                self.assertTrue(handler._processing_lock.acquire(blocking=False))
                handler._processing_lock.release()
                self.assertEqual(len(handler.flush()), 1)
                self.assertEqual(statuses(), ["indexed", "indexed", "pending", "pending"])
                # Queued again by the next batch, but already listed: no second "queued" result.
                self.assertEqual(len([item for item in results if item["status"] == "queued"]), 1)
            finally:
                handler.close()
        # Closing finished one more batch; the rest stays pending and a restart requeues it.
        self.assertEqual(statuses(), ["indexed", "indexed", "indexed", "pending"])
        self.assertEqual(self.pipeline.recover(), [paths[3]])
        self.assertEqual(self.pipeline.process(paths[3])["status"], "indexed")

    def test_deleted_created_move_and_buffered_move_chain(self) -> None:
        source = self.document()
        file_id = self.pipeline.process(source)["file_id"]
        destination = source.with_name("destination.txt")
        source.rename(destination)
        handler = customHandler(buffer_seconds=10, pipeline=self.pipeline)
        try:
            handler.dispatch(FileDeletedEvent(str(source)))
            handler.dispatch(FileCreatedEvent(str(destination)))
            with patch.object(self.store, "embed", side_effect=AssertionError("Should adopt lost path")):
                data = handler.flush()
            self.assertIn("moved", [item["status"] for item in data])
            final = destination.with_name("final.txt")
            middle = destination.with_name("middle.txt")
            destination.rename(middle); middle.rename(final)
            handler.dispatch(FileMovedEvent(str(destination), str(middle)))
            handler.dispatch(FileMovedEvent(str(middle), str(final)))
            with patch.object(self.store, "embed", side_effect=AssertionError("Should collapse move chain")):
                data = handler.flush()
            self.assertEqual(len(data), 1, data)
            self.assertEqual(data[0]["file_id"], file_id)
            self.assertEqual(data[0]["path"], str(final))
        finally:
            handler.close()

    def test_copy_is_not_a_move_and_extension_change_reindexes(self) -> None:
        source = self.document()
        file_id = self.pipeline.process(source)["file_id"]
        copy = self.document("copy.txt", source.read_text())
        self.assertNotEqual(self.pipeline.process(copy)["file_id"], file_id)
        markdown = source.with_suffix(".md")
        source.rename(markdown)
        with patch.object(self.store, "embed", wraps=self.store.embed) as embed:
            result = self.pipeline.move(source, markdown)
        self.assertEqual(result["file_id"], file_id)
        self.assertEqual(embed.call_count, 1)

    def test_changed_move_and_overwritten_destination(self) -> None:
        source = self.document("source.txt")
        source_id = self.pipeline.process(source)["file_id"]
        destination = self.document("destination.txt", "Old destination")
        target_id = self.pipeline.process(destination)["file_id"]
        source.replace(destination)
        result = self.pipeline.move(source, destination)
        self.assertEqual(result["status"], "moved", result)
        with self.sessions() as db:
            self.assertIsNone(db.get(File, target_id))
            self.assertEqual(db.get(File, source_id).path, str(destination))
        changed = destination.with_name("changed.txt")
        destination.rename(changed)
        changed.write_text("New Kubernetes deployment content")
        result = self.pipeline.move(destination, changed)
        self.assertEqual(result["status"], "indexed", result)
        self.assertEqual(result["file_id"], source_id)

    def test_existing_chunk_schema_gets_locations_without_storing_text(self) -> None:
        old_engine = create_engine("sqlite:///:memory:")
        with old_engine.begin() as db:
            db.exec_driver_sql("CREATE TABLE files (id INTEGER PRIMARY KEY, path VARCHAR UNIQUE NOT NULL, hash VARCHAR NOT NULL, index_status VARCHAR NOT NULL)")
            db.exec_driver_sql("CREATE TABLE chunks (id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL, chunk_index INTEGER NOT NULL)")
            db.exec_driver_sql("INSERT INTO files VALUES (1, '/old.pdf', 'hash', 'indexed')")
            db.exec_driver_sql("INSERT INTO chunks VALUES (1, 1, 0)")
        initialize_database(old_engine)
        self.assertIn("heading", {column["name"] for column in inspect(old_engine).get_columns("chunks")})
        with old_engine.connect() as db:
            self.assertEqual(db.exec_driver_sql("SELECT index_status FROM files WHERE id=1").scalar(), "pending")
            self.assertEqual(db.exec_driver_sql("SELECT count(*) FROM chunks").scalar(), 1)
        old_engine.dispose()



    def test_move_change_after_path_update_invalidates_then_retries(self) -> None:
        source = self.document()
        file_id = self.pipeline.process(source)["file_id"]
        destination = source.with_name("moved.txt")
        source.rename(destination)
        calls = 0
        def change_on_final_hash(path: Path) -> str:
            nonlocal calls
            calls += 1
            if calls == 3:
                path.write_text("Changed after database path update")
            return hash_file(path)
        with patch("backend.fileTrack.pipeline.hash_file", side_effect=change_on_final_hash):
            result = self.pipeline.move(source, destination)
        self.assertEqual(result["status"], "retry", result)
        self.assertEqual(self.store.file_index.ntotal, 0)
        with self.sessions() as db:
            self.assertEqual(db.get(File, file_id).index_status, "pending")
        self.assertEqual(self.pipeline.process(destination)["file_id"], file_id)

    def test_move_chain_does_not_swallow_recreated_intermediate_file(self) -> None:
        source = self.document()
        original_id = self.pipeline.process(source)["file_id"]
        middle = source.with_name("middle.txt")
        final = source.with_name("final.txt")
        source.rename(middle); middle.rename(final)
        middle.write_text("A separate new file")
        handler = customHandler(buffer_seconds=10, pipeline=self.pipeline)
        try:
            handler.dispatch(FileMovedEvent(str(source), str(middle)))
            handler.dispatch(FileMovedEvent(str(middle), str(final)))
            handler.dispatch(FileCreatedEvent(str(middle)))
            results = handler.flush()
            self.assertEqual({result["status"] for result in results}, {"moved", "indexed"})
            with self.sessions() as db:
                self.assertEqual(db.get(File, original_id).path, str(final))
                self.assertIsNotNone(db.scalar(select(File).where(File.path == str(middle))))
        finally:
            handler.close()

    def test_folder_moved_out_removes_only_its_files(self) -> None:
        folder: Path = self.root / 'notes'
        folder.mkdir()
        (self.root / 'notes2').mkdir()
        inside: list[Path] = [self.document('notes/a.txt'), self.document('notes/b.txt', 'Plants need sunlight and water.')]
        kept: Path = self.document('notes2/c.txt', 'Kubernetes schedules containers.')
        for path in (*inside, kept):
            self.assertEqual(self.pipeline.process(path)['status'], 'indexed')
        folder.rename(self.root / 'trash')
        handler: customHandler = customHandler(buffer_seconds=10, pipeline=self.pipeline)
        try:
            # Only the folder reports, as when Finder moves it to the Trash.
            handler.dispatch(DirDeletedEvent(str(folder)))
            results: list[dict[str, Any]] = handler.flush()
        finally:
            handler.close()
        self.assertEqual([result['status'] for result in results], ['deleted', 'deleted'])
        self.assertEqual(self.indexed_paths(), [str(kept)])
        self.assertEqual(self.store.file_index.ntotal, 1)

    def test_real_watchdog_folder_moved_out_of_watched_tree(self) -> None:
        watched: Path = self.root / 'watched'
        folder: Path = watched / 'notes'
        folder.mkdir(parents=True)
        self.pipeline.process(self.document('watched/notes/a.txt'))
        handler: customHandler = customHandler(buffer_seconds=0.1, pipeline=self.pipeline)
        observer = Observer()
        observer.schedule(handler, str(watched), recursive=True)
        observer.start()
        try:
            sleep(0.5)  # FSEvents starts its stream on the observer thread
            folder.rename(self.root / 'trash')
            deadline: float = monotonic() + 5
            while self.indexed_paths() and monotonic() < deadline:
                sleep(0.05)
            self.assertEqual(self.indexed_paths(), [])
            self.assertEqual(self.store.file_index.ntotal, 0)
        finally:
            observer.stop()
            observer.join()
            handler.close()

    def test_case_only_rename_keeps_one_record(self) -> None:
        self.skip_unless_case_insensitive()
        source: Path = self.document('notes.md', '# Notes\nDocker containers package applications.')
        file_id: int = self.pipeline.process(source)['file_id']
        destination: Path = source.with_name('Notes.md')
        source.rename(destination)
        self.assertTrue(source.exists())  # the old spelling still opens the file
        handler: customHandler = customHandler(buffer_seconds=10, pipeline=self.pipeline)
        try:
            handler.dispatch(FileMovedEvent(str(source), str(destination)))
            with patch.object(self.store, 'embed', side_effect=AssertionError('Rename must not re-embed')):
                results: list[dict[str, Any]] = handler.flush()
        finally:
            handler.close()
        self.assertEqual([(result['status'], result['file_id']) for result in results], [('moved', file_id)])
        self.assertEqual(self.indexed_paths(), [str(destination)])
        hits = SearchEngine(self.store, self.sessions).search('Docker containers', k=5, mode='files')
        self.assertEqual([hit.path for hit in hits], [str(destination)])

    def test_case_only_rename_while_not_watching_is_adopted(self) -> None:
        self.skip_unless_case_insensitive()
        source: Path = self.document('report.txt')
        file_id: int = self.pipeline.process(source)['file_id']
        destination: Path = source.with_name('Report.txt')
        source.rename(destination)
        with patch.object(self.store, 'embed', side_effect=AssertionError('Rename must not re-embed')):
            result: dict[str, Any] = self.pipeline.process(destination)
            self.assertEqual((result['status'], result['file_id']), ('moved', file_id))
            # A late event with the old spelling reaches the same file.
            self.assertEqual(self.pipeline.process(source)['status'], 'unchanged')
        self.assertEqual(self.indexed_paths(), [str(destination)])

    def test_real_watchdog_case_only_rename(self) -> None:
        self.skip_unless_case_insensitive()
        watched: Path = self.root / 'watched'
        watched.mkdir()
        source: Path = self.document('watched/python_environments.md', '# Python\nA virtual environment isolates packages.')
        file_id: int = self.pipeline.process(source)['file_id']
        destination: Path = source.with_name('Python_environments.md')
        handler: customHandler = customHandler(buffer_seconds=0.1, pipeline=self.pipeline)
        observer = Observer()
        observer.schedule(handler, str(watched), recursive=True)
        observer.start()
        try:
            sleep(0.5)  # FSEvents starts its stream on the observer thread
            source.rename(destination)
            deadline: float = monotonic() + 5
            while self.indexed_paths() != [str(destination)] and monotonic() < deadline:
                sleep(0.05)
            sleep(0.5)  # a duplicate record would show up by now
            self.assertEqual(self.indexed_paths(), [str(destination)])
            with self.sessions() as db:
                self.assertEqual(db.scalar(select(File.id)), file_id)
        finally:
            observer.stop()
            observer.join()
            handler.close()

    def test_real_watchdog_case_only_folder_rename(self) -> None:
        self.skip_unless_case_insensitive()
        watched: Path = self.root / 'watched'
        (watched / 'neww').mkdir(parents=True)
        for name, text in (('a.txt', 'Docker containers package applications.'), ('b.md', '# Plants\nPlants need sunlight.')):
            self.pipeline.process(self.document(f'watched/neww/{name}', text))
        expected: list[str] = [str(watched / 'Neww' / name) for name in ('a.txt', 'b.md')]
        handler: customHandler = customHandler(buffer_seconds=0.1, pipeline=self.pipeline)
        observer = Observer()
        observer.schedule(handler, str(watched), recursive=True)
        observer.start()
        try:
            sleep(0.5)  # FSEvents starts its stream on the observer thread
            with patch.object(self.store, 'embed', side_effect=AssertionError('Rename must not re-embed')):
                (watched / 'neww').rename(watched / 'Neww')
                deadline: float = monotonic() + 5
                while self.indexed_paths() != expected and monotonic() < deadline:
                    sleep(0.05)
                sleep(0.5)  # a duplicate record would show up by now
            self.assertEqual(self.indexed_paths(), expected)
        finally:
            observer.stop()
            observer.join()
            handler.close()


if __name__ == '__main__':
    unittest.main()
