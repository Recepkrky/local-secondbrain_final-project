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
from watchdog.events import FileCreatedEvent, FileModifiedEvent, FileMovedEvent
from watchdog.observers import Observer

from backend.database.main import Chunk, File, Folder, FolderFile, Link, initialize_database
from backend.embedding.main import EmbeddingStore, chunk_text, load_model
from backend.fileTrack.customHandler import customHandler
from backend.fileTrack.pipeline import FilePipeline, extract_text, hash_file, is_supported_file, wait_for_stable_file


class IndexingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.model = load_model()

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root: Path = Path(self.temporary.name)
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
            for table in (Folder, FolderFile, Link):
                self.assertEqual(list(db.scalars(select(table))), [])
        self.assertEqual({c['name'] for c in inspect(self.engine).get_columns('chunks')},
                         {'id', 'file_id', 'chunk_index'})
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
        for name in ('report.txt', 'report.PDF'):
            self.assertTrue(is_supported_file(self.root / name))
        for name in ('report.md', '.report.txt', '~$report.pdf', 'report.tmp.txt', 'report.txt~'):
            self.assertFalse(is_supported_file(self.root / name), name)
        excluded: Path = self.root / 'private'
        self.assertFalse(is_supported_file(excluded / 'report.txt', (excluded,)))
        self.assertEqual(self.pipeline.process(self.root / 'unsupported.md')['status'], 'ignored')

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


if __name__ == '__main__':
    unittest.main()
