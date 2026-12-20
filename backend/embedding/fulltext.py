"""Keyword (BM25) search over chunks, fused with the vector search (backend/embedding/search.py).

Two contentless SQLite FTS5 tables keep only the inverted index, never a copy of the text (chunk
text stays in the user's files, as before):
- `chunk_words`: whole words (unicode61, diacritics removed): exact terms, names, course codes;
- `chunk_trigrams`: three-letter pieces: Turkish suffixes ("algoritması" finds "algoritma").
The row id is the chunk id. The file pipeline (backend/fileTrack/pipeline.py) writes and removes
rows with the chunks; files indexed before these tables existed are filled in once (backfill).

Measured on 220 queries over the user's 1,721 chunks (vector only → fused): MRR@10 0.58 → 0.62,
Recall@5 0.70 → 0.75, Turkish queries on Turkish files Recall@5 0.91 → 1.00.
"""
import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Sequence

from sqlalchemy import text
from sqlalchemy.orm import Session

TABLES: tuple[str, str] = ("chunk_words", "chunk_trigrams")
# contentless_delete needs SQLite 3.43; older builds keep vector-only search.
AVAILABLE: bool = sqlite3.sqlite_version_info >= (3, 43, 0)
RRF_K: int = 60          # reciprocal rank fusion constant (the usual value)
CANDIDATES: int = 50     # results taken from each list before fusing
WORD = re.compile(r"\w+", re.UNICODE)

CREATE: dict[str, str] = {
    "chunk_words": "CREATE VIRTUAL TABLE IF NOT EXISTS chunk_words USING fts5("
                   "text, content='', contentless_delete=1, tokenize='unicode61 remove_diacritics 2')",
    "chunk_trigrams": "CREATE VIRTUAL TABLE IF NOT EXISTS chunk_trigrams USING fts5("
                      "text, content='', contentless_delete=1, tokenize='trigram')",
}


def create(connection) -> None:
    """Create the tables (migration fulltext_v7); a no-op where SQLite is too old."""
    if AVAILABLE:
        for statement in CREATE.values():
            connection.exec_driver_sql(statement)


def ready(database: Session) -> bool:
    if not AVAILABLE:
        return False
    names = set(database.execute(text(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ('chunk_words', 'chunk_trigrams')")).scalars())
    return names == set(TABLES)


# Chunk text kept with the index (chunk_texts, migration chunk_texts_v9): search reads it instead of
# re-reading each result's file, which re-ran OCR on scanned PDFs and images on every question and
# took minutes (chat requests timed out after 120 s even for "hello").
TEXTS_TABLE = "chunk_texts"
CREATE_TEXTS = "CREATE TABLE IF NOT EXISTS chunk_texts (chunk_id INTEGER PRIMARY KEY, text TEXT NOT NULL)"


def has_texts(database: Session) -> bool:
    return database.execute(text(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'chunk_texts'")).first() is not None


def texts(database: Session, chunk_ids: Sequence[int]) -> dict[int, str]:
    """Stored text of these chunks (missing ones are absent)."""
    found: dict[int, str] = {}
    if not chunk_ids or not has_texts(database):
        return found
    for start in range(0, len(chunk_ids), 500):
        part = list(chunk_ids[start:start + 500])
        marks = ", ".join(f":id{i}" for i in range(len(part)))
        for chunk_id, chunk_text in database.execute(
                text(f"SELECT chunk_id, text FROM chunk_texts WHERE chunk_id IN ({marks})"),
                {f"id{i}": value for i, value in enumerate(part)}):
            found[chunk_id] = chunk_text
    return found


def text_ids(database: Session) -> set[int]:
    if not has_texts(database):
        return set()
    return set(database.execute(text("SELECT chunk_id FROM chunk_texts")).scalars())


def write(database: Session, chunks: Iterable[tuple[int, str]]) -> None:
    """Keep chunk texts and index them under their chunk ids (call in the transaction that adds
    the chunks)."""
    chunks = list(chunks)
    if has_texts(database):
        for chunk_id, chunk_text in chunks:
            database.execute(text("INSERT OR REPLACE INTO chunk_texts(chunk_id, text) VALUES (:id, :text)"),
                             {"id": chunk_id, "text": chunk_text})
    if not ready(database):
        return
    for chunk_id, chunk_text in chunks:
        database.execute(text("INSERT INTO chunk_words(rowid, text) VALUES (:id, :text)"),
                         {"id": chunk_id, "text": chunk_text})
        database.execute(text("INSERT INTO chunk_trigrams(rowid, text) VALUES (:id, :text)"),
                         {"id": chunk_id, "text": chunk_text.casefold()})


def remove(database: Session, chunk_ids: Sequence[int]) -> None:
    """Drop chunks (call before or with deleting their Chunk rows)."""
    if not chunk_ids:
        return
    tables = (TABLES if ready(database) else ()) + ((TEXTS_TABLE,) if has_texts(database) else ())
    for table in tables:
        key = "chunk_id" if table == TEXTS_TABLE else "rowid"
        for start in range(0, len(chunk_ids), 500):
            part = list(chunk_ids[start:start + 500])
            marks = ", ".join(f":id{i}" for i in range(len(part)))
            database.execute(text(f"DELETE FROM {table} WHERE {key} IN ({marks})"),
                             {f"id{i}": value for i, value in enumerate(part)})


def indexed_ids(database: Session) -> set[int]:
    if not ready(database):
        return set()
    return set(database.execute(text("SELECT rowid FROM chunk_words")).scalars())


def _expression(query: str, trigram: bool) -> str:
    words = WORD.findall(query)
    if trigram:
        # A prefix of each word (3-5 letters) as a substring: covers suffixed Turkish forms.
        terms = [word.casefold()[:5] for word in words if len(word) >= 3]
    else:
        terms = [word for word in words if len(word) > 1]
    return " OR ".join('"%s"' % term.replace('"', "") for term in dict.fromkeys(terms))


def keyword_ranks(database: Session, query: str, limit: int = CANDIDATES) -> list[list[int]]:
    """Chunk ids by BM25, best first: one list per table (empty where unavailable)."""
    if not ready(database):
        return []
    lists: list[list[int]] = []
    for table, trigram in (("chunk_words", False), ("chunk_trigrams", True)):
        expression = _expression(query, trigram)
        if not expression:
            lists.append([])
            continue
        lists.append(list(database.execute(text(
            f"SELECT rowid FROM {table} WHERE {table} MATCH :q ORDER BY bm25({table}) LIMIT :n"),
            {"q": expression, "n": limit}).scalars()))
    return lists


def fuse(lists: Iterable[Sequence[int]], k: int = RRF_K) -> list[int]:
    """Reciprocal rank fusion: each list adds 1 / (k + rank) to a chunk's score."""
    score: dict[int, float] = defaultdict(float)
    for ranked in lists:
        for rank, chunk_id in enumerate(ranked):
            score[chunk_id] += 1.0 / (k + rank + 1)
    return sorted(score, key=lambda chunk_id: -score[chunk_id])
