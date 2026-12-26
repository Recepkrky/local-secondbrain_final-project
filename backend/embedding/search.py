import argparse
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Sequence

import numpy as np
from sqlalchemy import create_engine, or_, select
from sqlalchemy.orm import Session, sessionmaker

from backend.database.main import DATABASE_PATH, Chunk, File, Link, session
from backend.embedding import fulltext
from backend.embedding.main import INDEX_DIR, EmbeddingStore, VectorArray
from backend.fileTrack.pipeline import FileChanged, hash_file, read_document
from backend.parser import Document


@dataclass(frozen=True)
class SearchResult:
    score: float
    file_id: int
    chunk_id: int
    chunk_index: int
    path: str
    text: str
    page: int | None
    heading: str | None

    @property
    def location(self) -> str:
        parts: list[str] = [self.path]
        if self.page is not None:
            parts.append(f"p.{self.page}")
        if self.heading:
            parts.append(self.heading)
        return " › ".join(parts)


class SearchEngine:
    def __init__(self, embeddings: EmbeddingStore | None = None,
                 sessions: sessionmaker[Session] = session) -> None:
        self.embeddings: EmbeddingStore = embeddings or EmbeddingStore()
        self.sessions: sessionmaker[Session] = sessions
        self.warnings: list[str] = []

    def search(self, query: str, k: int = 5,
               mode: Literal["chunks", "files"] = "chunks") -> list[SearchResult]:
        if k < 1 or mode not in {"chunks", "files"} or not query.strip():
            raise ValueError("Use a non-empty query, k >= 1, and mode chunks or files")
        self.warnings = []
        # Refresh the published snapshot so a running watcher can update the index.
        try:
            self.embeddings.reload()
        except FileNotFoundError:
            self.embeddings.reload()
        index: Any = self.embeddings.chunk_index if mode == "chunks" else self.embeddings.file_index
        if not index.ntotal:
            return []
        vector: VectorArray = self.embeddings.embed_query(query)
        wanted: int = max(k * 4, 20) if mode == "files" else max(k * 4, fulltext.CANDIDATES)
        scores, ids = index.search(vector, min(int(index.ntotal), wanted))
        ranked: list[tuple[float | None, int]] = [
            (float(score), int(identifier)) for score, identifier in zip(scores[0], ids[0]) if identifier >= 0]
        documents: dict[int, Document | None] = {}
        results: list[SearchResult] = []
        with self.sessions() as database:
            if mode == "chunks":
                # Hybrid: the vector list fused with the BM25 lists (backend/embedding/fulltext.py).
                keyword: list[list[int]] = fulltext.keyword_ranks(database, query)
                if any(keyword):
                    dense_score = dict((identifier, score) for score, identifier in ranked)
                    ranked = [(dense_score.get(identifier), identifier)
                              for identifier in fulltext.fuse([[i for _, i in ranked], *keyword])]
            # Texts kept at indexing: no file is re-read (or re-OCR'd) for a stored chunk.
            stored: dict[int, str] = fulltext.texts(database, [identifier for _, identifier in ranked]) \
                if mode == "chunks" else {}
            unchanged: dict[int, bool] = {}
            for score, identifier in ranked:
                if mode == "chunks":
                    chunk: Chunk | None = database.get(Chunk, int(identifier))
                    file: File | None = database.get(File, chunk.file_id) if chunk is not None else None
                    candidates: list[Chunk] = [chunk] if chunk is not None else []
                else:
                    file = database.get(File, int(identifier))
                    candidates = list(database.scalars(select(Chunk).where(Chunk.file_id == int(identifier))))
                if file is None or file.index_status != "indexed":
                    continue
                record: dict[str, Any] = self.embeddings.records.get(str(file.id), {})
                if record.get("hash") != file.hash:
                    continue
                valid_chunks: set[int] = set(record.get("chunk_ids", []))
                candidates = [chunk for chunk in candidates if chunk.id in valid_chunks]
                if mode == "files":
                    candidates.sort(key=lambda chunk: float(np.dot(
                        vector[0], self.embeddings.chunk_index.reconstruct(chunk.id)
                    )), reverse=True)
                for chunk in candidates:
                    text: str | None = (stored[chunk.id] if chunk.id in stored and self._unchanged(file, unchanged)
                                        else None) or self._read_chunk(file, chunk, documents)
                    if text is None:
                        continue
                    if score is None:  # found by keywords only: still report its cosine similarity
                        score = float(np.dot(vector[0], self.embeddings.chunk_index.reconstruct(chunk.id)))
                    results.append(SearchResult(float(score), file.id, chunk.id, chunk.chunk_index,
                                                file.path, text, chunk.page, chunk.heading))
                    break
                if len(results) >= k:
                    break
        return results

    def linked(self, query: str, hits: Sequence[SearchResult]) -> SearchResult | None:
        """The passage closest to the query from a file linked to one of the hits' files (one step
        in the graph of file links), or None. Files among the hits are not returned again; links
        the user dismissed, and unconfirmed ones made for older file versions, are not followed."""
        found: set[int] = {hit.file_id for hit in hits}
        if not found or not query.strip():
            return None
        with self.sessions() as database:
            neighbours: dict[int, File] = {}
            for edge in database.scalars(select(Link).where(
                    or_(Link.source_id.in_(found), Link.target_id.in_(found)), Link.decision != "rejected")):
                ends: list[File | None] = [database.get(File, edge.source_id), database.get(File, edge.target_id)]
                if any(file is None or file.index_status != "indexed" for file in ends):
                    continue
                if edge.decision == "suggested" and [file.hash for file in ends] != [edge.source_hash, edge.target_hash]:
                    continue
                neighbours.update((file.id, file) for file in ends if file.id not in found)
            if not neighbours:
                return None
            vector: VectorArray = self.embeddings.embed_query(query)[0]
            ranked: list[tuple[float, int]] = []
            for file in neighbours.values():
                record: dict[str, Any] = self.embeddings.records.get(str(file.id), {})
                if record.get("hash") == file.hash:
                    ranked += [(float(np.dot(vector, self.embeddings.chunk_index.reconstruct(int(identifier)))),
                                int(identifier)) for identifier in record.get("chunk_ids", [])]
            documents: dict[int, Document | None] = {}
            for score, identifier in sorted(ranked, reverse=True):
                chunk: Chunk | None = database.get(Chunk, identifier)
                if chunk is None or chunk.file_id not in neighbours:
                    continue
                file = neighbours[chunk.file_id]
                text: str | None = self._read_chunk(file, chunk, documents)
                if text is None:  # the file changed since it was indexed
                    del neighbours[file.id]
                    continue
                return SearchResult(score, file.id, chunk.id, chunk.chunk_index, file.path, text,
                                    chunk.page, chunk.heading)
        return None

    def _unchanged(self, file: File, cache: dict[int, bool]) -> bool:
        """The file still matches what was indexed (hashing is fast; parsing and OCR were the slow part)."""
        if file.id not in cache:
            try:
                cache[file.id] = hash_file(Path(file.path)) == file.hash
            except OSError as error:
                self.warnings.append(f"{file.path}: {error}")
                cache[file.id] = False
        return cache[file.id]


    def _read_chunk(self, file: File, chunk: Chunk, cache: dict[int, Document | None]) -> str | None:
        # The text kept at indexing (fulltext.chunk_texts) first: link validation and the passages
        # view call this directly, and re-reading meant re-running OCR (minutes for a scanned book).
        with self.sessions() as database:
            stored: str | None = fulltext.texts(database, [chunk.id]).get(chunk.id)
        # Checked once per call's cache (a search, a link validation): files can change in between.
        if stored is not None and self._unchanged(file, cache.setdefault(("hashes",), {})):  # type: ignore[arg-type]
            return stored
        if file.id not in cache:
            try:
                path: Path = Path(file.path)
                if hash_file(path) != file.hash:
                    raise FileChanged("Source no longer matches the indexed hash")
                document: Document = read_document(path)
                if hash_file(path) != file.hash:
                    raise FileChanged("Source changed during retrieval")
                cache[file.id] = document
            except Exception as error:
                self.warnings.append(f"{file.path}: {error}")
                cache[file.id] = None
        document = cache[file.id]
        if document is None:
            return None
        if (chunk.section_index is None or chunk.start_char is None or chunk.end_char is None
                or not 0 <= chunk.section_index < len(document.sections)):
            self.warnings.append(f"{file.path}: missing source offsets; let the watcher re-index this file")
            return None
        section = document.sections[chunk.section_index]
        if (section.page != chunk.page or section.heading != chunk.heading
                or not 0 <= chunk.start_char < chunk.end_char <= len(section.text)):
            self.warnings.append(f"{file.path}: parsed source locations no longer match the index")
            return None
        return section.text[chunk.start_char:chunk.end_char]


def main() -> None:
    parser = argparse.ArgumentParser(description="Search indexed local files with BGE and FAISS")
    parser.add_argument("query", nargs="?", help="Omit for interactive search")
    parser.add_argument("-k", type=int, default=5)
    parser.add_argument("--mode", choices=("chunks", "files"), default="chunks")
    parser.add_argument("--database", type=Path, default=DATABASE_PATH)
    parser.add_argument("--index-dir", type=Path, default=INDEX_DIR)
    arguments = parser.parse_args()
    if arguments.k < 1:
        parser.error("-k must be at least 1")
    if not arguments.database.is_file() or not (arguments.index_dir / "current.json").is_file():
        parser.exit(1, "No saved database/index found. Run the file watcher first.\n")
    engine = create_engine(f"sqlite:///{arguments.database.resolve()}")
    searcher = SearchEngine(EmbeddingStore(arguments.index_dir), sessionmaker(bind=engine))
    try:
        while True:
            query: str = arguments.query if arguments.query is not None else input("Query (empty to quit): ").strip()
            if not query.strip():
                break
            hits: list[SearchResult] = searcher.search(query, arguments.k, arguments.mode)
            for rank, hit in enumerate(hits, 1):
                snippet: str = " ".join(hit.text.split())
                print(f"{rank}. [{hit.score:.3f}] {hit.location}\n   {snippet[:160]}{'…' if len(snippet) > 160 else ''}")
            if not hits:
                print("No current matching passages found.")
            for warning in searcher.warnings:
                print(f"Warning: {warning}")
            if arguments.query is not None:
                break
    except (EOFError, KeyboardInterrupt):
        pass
    except Exception as error:
        parser.exit(1, f"Search failed: {error}\n")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
