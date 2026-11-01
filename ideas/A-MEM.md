# A-MEM and Our Planned Implementation

## What is A-MEM?

A-MEM is an agent memory approach inspired by Zettelkasten. It organizes experiences into interconnected notes rather than storing only isolated text chunks.

Each note includes:
- Content and timestamp.
- Keywords, tags, and a contextual description.
- An embedding for semantic retrieval.
- Links to related memories.

When a new memory arrives, the system retrieves similar notes, uses an LLM to identify meaningful connections, and may update existing notes. This process is called **memory evolution**.

## Our Planned Adaptation

We will use an A-MEM-inspired approach alongside our existing SQLite and FAISS system.

1. Capture and deduplicate browser, AT-SPI, and file activity.
2. Group meaningful activities into contexts and segments.
3. Create compact memory notes for decisions, useful findings, and completed segments.
4. Use embeddings to retrieve candidate related memories.
5. Ask the local LLM to propose evidence-backed links.
6. Update only affected notes when new information changes their meaning.

We will not create a permanent memory for every event or duplicate the full contents of local files.

## User-Visible Connections

Our links support both agent retrieval and user navigation.

Visible links should have a clear meaning and supporting evidence. Users can accept, reject, or create links; automatic updates must preserve those choices.

## Storage and Resource Control

- **SQLite:** Notes, metadata, source references, and relationships.
- **FAISS:** Memory embeddings, kept distinct from file/chunk indexes.
- **Original files:** Remain the source of document content.

Memory processing will run in bounded background batches. Deleting a source must remove or invalidate memories and links derived from it.

## Relationship to RAG

File RAG retrieves source passages. The memory layer retrieves past decisions, experiences, and connections. Both can contribute evidence to the LLM’s answer.

Reference: https://arxiv.org/abs/2502.12110
