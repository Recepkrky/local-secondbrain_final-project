# Embedding and retrieval

`main.py` retains BGE token chunking and the two FAISS indexes. `chunk_document()`
chunks each parser section separately and carries page/heading plus source offsets.

`search.py` searches the published persistent indexes:

```bash
python -m backend.embedding.search "Docker dependencies" -k 5
python -m backend.embedding.search "Docker dependencies" --mode files
```

Default (chunk) mode is a hybrid search: the chunk-vector list is fused (reciprocal
rank fusion, k = 60) with two BM25 keyword lists from `fulltext.py`: whole words
(exact terms, names, course codes) and three-letter pieces (Turkish suffixes:
"algoritma" finds "algoritması"). File mode ranks averaged file vectors and selects a
supporting chunk using query/chunk similarity. BGE's query instruction is applied to
queries only. Results contain score (always the query/chunk cosine similarity, also
for a chunk found by keywords only), file/chunk IDs, source path, page/heading and the
passage read from the source file into RAM.

`SearchEngine.linked(query, hits)` follows the file links one step: from the files linked to
those of the results it returns the passage closest to the query. The chat adds it as one
more, shorter source after the search results, whose order it does not change; links the user
dismissed are not followed. Its effect on the answers has not been measured.

The keyword tables are contentless SQLite FTS5 tables (`chunk_words`,
`chunk_trigrams`, migration `fulltext_v7`): they hold the inverted index only, no copy
of the text. The file pipeline writes and removes their rows with the chunks; files
indexed before them are filled in once in the background when watching starts. With
SQLite older than 3.43 they are not created and the search stays vector-only.

Measured on 220 queries generated from the user's 1,721 chunks (Turkish and English
course files; file-level MRR@10 / Recall@5): vector only 0.58 / 0.70, hybrid
0.62 / 0.75 (better on 62 queries, worse on 24); Turkish queries on Turkish files
Recall@5 0.91 → 1.00. Turkish queries on English files stay weak (Recall@5 ~0.2 to
0.3): an English-only embedding model; the multilingual MiniLM reaches ~0.75 there.

Only matching indexed file hashes and manifest chunk IDs are accepted. Source
hashes are checked before/after parsing. Chunk text is kept in SQLite (`chunk_texts`, migration `chunk_texts_v9`), written and removed
with the chunks: search used to re-read every result's file, re-running OCR on scanned PDFs and
images on every question (minutes; chat timed out after 120 s even for "hello"). The file's hash
is still checked before a stored text is used, so a changed or deleted file is not shown. Texts of
files indexed earlier are filled in once by the backfill when watching starts. There is no LLM generation step: this is retrieval for standalone search
or a later RAG integration.

See the [root README](../../README.md) for installation/model setup and
[implementation notes](../../md_files/04_PARSER_RETRIEVAL_MOVES.md) for details.
