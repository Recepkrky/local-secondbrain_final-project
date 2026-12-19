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


def write(database: Session, chunks: Iterable[tuple[int, str]]) -> None:
    """Index chunk texts under their chunk ids (call in the transaction that adds the chunks)."""
    if not ready(database):
        return
    for chunk_id, chunk_text in chunks:
        database.execute(text("INSERT INTO chunk_words(rowid, text) VALUES (:id, :text)"),
                         {"id": chunk_id, "text": chunk_text})
        database.execute(text("INSERT INTO chunk_trigrams(rowid, text) VALUES (:id, :text)"),
                         {"id": chunk_id, "text": chunk_text.casefold()})


def remove(database: Session, chunk_ids: Sequence[int]) -> None:
    """Drop chunks (call before or with deleting their Chunk rows)."""
    if not chunk_ids or not ready(database):
        return
    for table in TABLES:
        for start in range(0, len(chunk_ids), 500):
            part = list(chunk_ids[start:start + 500])
            marks = ", ".join(f":id{i}" for i in range(len(part)))
            database.execute(text(f"DELETE FROM {table} WHERE rowid IN ({marks})"),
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
