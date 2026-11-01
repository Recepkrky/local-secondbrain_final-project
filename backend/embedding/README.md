# Embedding and retrieval

`main.py` retains BGE token chunking and the two FAISS indexes. `chunk_document()`
chunks each parser section separately and carries page/heading plus source offsets.

`search.py` searches the published persistent indexes:

```bash
python -m backend.embedding.search "Docker dependencies" -k 5
python -m backend.embedding.search "Docker dependencies" --mode files
```

Default mode ranks chunk vectors. File mode ranks averaged file vectors and
selects a supporting chunk using query/chunk similarity. BGE's query instruction
is applied to queries only. Results contain score, file/chunk IDs, source path,
page/heading and the passage read from the source file into RAM.

Only matching indexed file hashes and manifest chunk IDs are accepted. Source
hashes are checked before/after parsing. No chunk text or vector copies are added
to SQLite. There is no LLM generation step: this is retrieval for standalone search
or a later RAG integration.

See the [root README](../../README.md) for installation/model setup and
[implementation notes](../../md_files/04_PARSER_RETRIEVAL_MOVES.md) for details.
