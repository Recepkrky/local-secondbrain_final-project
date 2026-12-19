# Recep's new commits — implementation review and next steps

Review date: **18 December 2026**. Repository: `Recepkrky/local-secondbrain_final-project`.

## 1. What was updated locally

- Fetched the remote repository and advanced local `recep` from `49b0178` to **`050536d60cb6ec3b896fe22da63c045cf4726478`**, matching `origin/recep`.
- This was a fast-forward of the matching local branch. The checked-out branch remains **`hakan`**; no Recep changes were merged or cherry-picked into it.
- The existing uncommitted changes in `hakan`'s `main_plan.md` were preserved.
- The review examines the fetched source, tests, documentation, and supporting UI assets. Isolated checks run under `/tmp`, without starting collectors against your real history or migrating your real database.

**Short explanation:** Recep has moved Core from separate working modules toward an integrated desktop application: file-grounded chat, browser reception, an activity timeline, and automatic segment/context grouping. Several other screens are still frontend implementations rather than complete backend features.

## 2. Which commits are new?

All six new first-parent commits are dated **15 December 2026**:

| Commit | What it does |
|---|---|
| [`5b255d1`](https://github.com/Recepkrky/local-secondbrain_final-project/commit/5b255d13689d74e61548b3fa60e93e423117be07) | Merges `hakan` into `recep`, reconciles the source-history schema and collectors, and keeps ONNX embeddings. |
| [`064af60`](https://github.com/Recepkrky/local-secondbrain_final-project/commit/064af60697e53b7ed9de5a6efe43cee989f2f824) | Replaces the old roadmap with the new phased plan and draft API catalog. |
| [`1128f7e`](https://github.com/Recepkrky/local-secondbrain_final-project/commit/1128f7eec61af0a948f77086a5635015b460e620) | Adds YouTube viewing records and improves playlist save/removal detection. |
| [`ea8ae25`](https://github.com/Recepkrky/local-secondbrain_final-project/commit/ea8ae25e8940cc9dcef41a483794954f1972d2bb) | Ports the Swiss design and workspace screens into Tauri/React. |
| [`e173f34`](https://github.com/Recepkrky/local-secondbrain_final-project/commit/e173f3489cde79e5a46b878e462ef0569bf049cb) | Connects RAG chat, adds the activity timeline, embeds the browser receiver, and prevents duplicate recording processes. |
| [`050536d`](https://github.com/Recepkrky/local-secondbrain_final-project/commit/050536d60cb6ec3b896fe22da63c045cf4726478) | Implements segment/context processing, database migration, editing operations, and the Contexts UI. |

Git reports **nine newly reachable commits** relative to the previous local `recep`, because the merge also brings in three `hakan` commits. Those inherited changes should not be counted as nine independently written Recep features. Comparing against `hakan` also includes older Recep-only history, so its larger commit count is not a count of newly written features either.

## 3. Integration of the two implementations

The merge uses the shared source-specific tables: `desktop_activities`, `file_events`, `browser_captures`, and `media_spans`. Observation writes are reconciled through `backend/activity/intake.py`, while browser-resource storage retains the distinction between a resource's state and its capture history.

macOS window/media code now lives under `backend/activity/desktop/`, alongside the existing Linux collector. The macOS polling entry point is `tracker.py`; `main.py` remains the AT-SPI entry point. Matching folder placement does **not** mean both operating systems now have equivalent runtime integration.

The desktop app now launches **`python -m backend.server.main`**. This is the integrated server; `backend/server/desktop.py` remains as a separate, more limited server. New desktop operations should be designed against the actual launched entry point, rather than accidentally extending only the older file.

**Linux limitation:** `tracker.load_source()` tries to import `backend/activity/desktop/linux.py`, which is absent. It reports focus-span tracking as unavailable and points to the standalone AT-SPI collector. Linux/macOS desktop collection is therefore not yet unified in the integrated server. Media announcements are also implemented for macOS; Linux integration still needs explicit work.

## 4. Embeddings and file tracking

### ONNX embeddings

[`backend/embedding/main.py`](https://github.com/Recepkrky/local-secondbrain_final-project/blob/050536d60cb6ec3b896fe22da63c045cf4726478/backend/embedding/main.py) runs `BAAI/bge-small-en-v1.5` through ONNX Runtime, with the tokenizer from `tokenizers`:

- The model revision is pinned.
- Inputs are truncated to 512 tokens for inference.
- CLS pooling and L2 normalization produce the vectors.
- Inference batches are limited by token counts.
- Existing chunk-location metadata and FAISS responsibilities remain in the embedding module.

The reason documented in `md_files/MACOS_DUZELTMELERI.md` is a macOS conflict between the OpenMP runtimes bundled with PyTorch and FAISS. The document reports equivalence checks against the previous embeddings, so the switch is intended to preserve index compatibility. Its timing and equivalence measurements are Recep's recorded results, not new measurements made during this review.

**Simple explanation:** the embedding model still turns text into comparable vectors; the engine executing it changed to avoid a Mac crash and reduce dependencies.

### Watcher fixes

- Deleting or moving a whole directory out of the watched tree now schedules deletion of the indexed files beneath it.
- Case-only renames on case-insensitive disks preserve file identity instead of creating duplicate records.
- macOS path spelling/Unicode normalization is handled explicitly.
- Stability waiting accounts for how long a file has already been unchanged, avoiding a fresh full delay for every old file during startup.
- The server and standalone watcher share `start_watching()` and its initial reconciliation.

The default watched directory is still **`backend/fileTrack/core/`**. Registering multiple arbitrary project roots and implementing `.gitignore`/`.coreignore` matching remain unfinished. Filtering still uses hardcoded exclusions.

## 5. Browser changes, especially YouTube

[`watch.js`](https://github.com/Recepkrky/local-secondbrain_final-project/blob/050536d60cb6ec3b896fe22da63c045cf4726478/browser_extension/adapters/youtube/watch.js) records watching a video after at least **30 seconds of counted playback**. It captures video ID, title, channel, duration, watched seconds, completion, start time, and a viewing-session ID.

- Playback increments are measured from the player. Large time jumps are treated as seeks, and detected ads are excluded.
- Leaving/finishing the video flushes the record. Hiding the tab also saves progress.
- A viewing is an **item** identified by `videoId:sessionId`; another flush updates that viewing, while watching the same video again creates another item.
- Thus, “item” does not necessarily mean one lifetime row per video. The chosen identity is one viewing session; `videoId` connects repeated viewings conceptually.
- Playlist actions now distinguish saves and removals using confirmation notifications, handle new-playlist creation, and accept multi-channel cards.

The browser receiver runs inside the integrated desktop backend on a separate thread, normally at `127.0.0.1:8000`. A new capture emits `browser.capture` to the frontend. This makes launching the desktop app sufficient to start browser reception when enabled. Running the standalone receiver at the same port can still produce a port conflict, which is reported in status.

## 6. The new RAG chat

[`backend/AI/rag.py`](https://github.com/Recepkrky/local-secondbrain_final-project/blob/050536d60cb6ec3b896fe22da63c045cf4726478/backend/AI/rag.py) now orchestrates file retrieval and local generation:

1. The frontend sends an `ask` request, including the question and recent conversation turns.
2. Search retrieves chunk passages; the default is five.
3. Passages become numbered sources with file/chunk IDs, paths, page/heading locations, scores, and text.
4. Qwen receives the sources and is asked to answer with citations or return `NOT_FOUND`.
5. An optional embedding check compares the answer with the passages; the integrated server supplies this when available. Its current threshold is **0.60**.
6. The response identifies its basis as `files`, `general`, or `none`, and includes source/citation information.

The default mode answers only from files. An optional fallback or separate request asks for general knowledge and labels that answer accordingly. Up to three earlier turns are included; the previous question also enriches the retrieval query.

**Limits to understand:**

- Answer–passage similarity measures topical closeness; it does not prove every factual claim or citation is correct. The code can attach the closest source when an answer omits citations, which also needs evaluation.
- Prompt size uses passage/history character limits rather than a complete tokenizer-based context budget. Larger `k` values, long questions, or configuration changes need validation against `n_ctx`.
- The UI's word-by-word presentation is **an animation after the complete answer arrives**. It is not backend token streaming: `App.tsx` awaits `ask()`, then `ChatMessage.tsx` reveals words using a timer.
- This path searches indexed files. It does not yet answer from browser-resource bodies or context/segment history through dedicated retrieval tools.
- Chat turns live in component state; this is not the draft API's persisted conversation/message service.

## 7. Segment/context processing: the biggest architectural change

[`backend/context/`](https://github.com/Recepkrky/local-secondbrain_final-project/tree/050536d60cb6ec3b896fe22da63c045cf4726478/backend/context) contains a new pipeline:

| File          | Responsibility                                                                                                                            |
| ------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `items.py`    | Converts recorded evidence into normalized items, enriches browser windows with matching captures, detects anchors, and identifies noise. |
| `flow.py`     | Groups sessions and topic threads; computes segment centroids and context decisions.                                                      |
| `pipeline.py` | Loads pending/open-session evidence, processes it, revisits unassigned segments, and writes results transactionally.                      |
| `job.py`      | Runs at startup, every five minutes, or on request; caches up to 4,096 text embeddings.                                                   |
| `queries.py`  | Lists contexts/segments and applies user rename, confirm, merge, and move decisions.                                                      |

### What the algorithm actually does

1. **Clean observations.** Normalize notification counts, browser suffixes, terminal decorations, and similar title noise. Core/player windows, idle spans, and very brief switches are excluded from topical evidence. A browser capture can enrich the corresponding window instead of becoming duplicate evidence.
2. **Build sessions.** A 15-minute activity gap separates sessions. An ongoing focused window is considered so a not-yet-completed span does not prematurely close a session.
3. **Group topic threads within a session.** Average-linkage clustering uses item embeddings at **0.60** similarity. Related same-site activity gets a continuity bonus; shared project/repository/document/playlist anchors keep a thread together. Interleaving A–B–A can belong to the same thread.
4. **Choose a context.** A matching primary anchor wins first. Otherwise centroid matching requires **0.70** similarity and a **0.03** lead over the next candidate. Anchored work is deliberately kept separate from differently anchored contexts unless the user merges it.
5. **Create or defer.** Sufficient work—currently ten minutes—can open a **provisional context**. Shorter unassigned segments can accumulate evidence and be reconsidered together. Threads under two minutes cannot independently open a context.
6. **Preserve user edits.** Explicit user assignments and user-provided names are protected from later automatic processing. Music is linked to overlapping segments.

Open-session segments are recomputed on later runs, with ID reuse based on their evidence. Closed unassigned segments are revisited. A process-local lock serializes pipeline writes and user edits.

**Simple explanation:** instead of asking a classifier “which of these five labels fits this activity?”, it groups related work first, then assigns or opens a longer-running context.

### ModernBERT is no longer on the main path

Recep kept the classifier/evaluation code but replaced production assignment with rules plus BGE similarities. His `main_plan.md` records poor ModernBERT results and limited separation of Turkish/short web titles by the English BGE model. These are useful preliminary experiments, not independently reproduced benchmark results or a settled model comparison.

The running context pipeline does **not** invoke Qwen to name contexts. `context_name()` currently uses an anchor or a representative title. The roadmap's suggestion that Qwen names unanchored contexts is future direction, not implemented behavior.

### Product decisions to discuss

- Earlier we planned to keep contexts/segments internal. Recep now exposes **Activity → Contexts**, including confirm, rename, merge, and move. Decide whether this is the intended product direction before porting it.
- The ten-minute creation rule, anchor separation, and English embeddings are heuristics. Different repositories can serve one goal; one repository can contain several goals. User corrections help, but these rules need representative evaluation.
- Filtering switches under five seconds can remove meaningful brief actions. Retain a way to evaluate false exclusions.
- This replaces the earlier decision-model/batch direction; it should be compared against that plan explicitly, not treated as an implementation of the same algorithm.

## 8. Database changes

[`context_flow_v3`](https://github.com/Recepkrky/local-secondbrain_final-project/blob/050536d60cb6ec3b896fe22da63c045cf4726478/backend/database/migrations.py) extends the shared schema:

- `segments.context_id` becomes nullable, allowing an episode to exist before its context is known.
- Segments store title, anchor, active seconds, embedding centroid/model, assignment method/reason/scores, and assignment time.
- Contexts support `provisional`, `active`, and `archived`, with naming provenance in `name_source`.
- Source rows retain `segment_id` and `context_id`. Their old composite relationship/check is removed; the pipeline and editing operations now maintain consistency between those fields.
- Media spans have a segment reference.

SQLite requires table rebuilding for these constraint changes. The migration runs transactionally, compares row counts, checks foreign keys, records its revision, and rolls back on errors. Tests cover row preservation and new constraints. Nevertheless, independently valid foreign keys no longer guarantee that a source row's context matches its segment's context; every writing path must preserve that invariant.

**Before integrating:** test on a copy of the real database, keep a backup, and check both row preservation and assignment consistency. This review did not migrate your real database.

## 9. Desktop UI: what is real and what is still local

| Area | Current state on `recep` |
|---|---|
| Swiss shell, orb, menus, themes | Ported into React/Tauri with reusable components. |
| Chat | Calls real RAG backend; citations and optional general-knowledge answers. No true generation streaming yet. |
| Activity timeline | Backend-backed windows, browser captures, file events, and music; refreshes from events. Availability depends on collectors/platform. |
| Contexts view | Backend-backed listing, refresh, confirm, rename, merge, and segment movement. |
| “Virtual directories” | Fetches indexed files using `files.list`; not a complete virtual-folder CRUD/membership interface. |
| Notes | Editable frontend records saved in `localStorage`; not Markdown notes written under `core/` or indexed by the watcher. |
| Reminders/calendar | Frontend calendar and reminder state in `localStorage`; not a backend notification scheduler. |
| Profile/system prompt/settings | Frontend storage and some working controls; unsupported controls are marked/disabled. Stored system-prompt editing does not replace the fixed RAG prompts. |
| Tools/plugins | Component/service status UI; not an implemented MCP client/plugin installation system. |

The new storage keys remove earlier demo defaults from normal display. That is not a backend data migration for notes/reminders. Their persistence and export are still a separate frontend concern.

Supporting assets include the particle-orb CSS with an MIT license and Archivo with an SIL Open Font License. Keep those license notices when moving the assets. The large generated particle stylesheet also accounts for much of the UI diff; changed-line count alone overstates the amount of application logic.

## 10. Communication and scheduling

The actual desktop path remains:

```text
React request → Tauri command → Rust child-process bridge
             → Python stdin/stdout JSON lines → response/event → React

Browser extension → local HTTP receiver → SQLite + frontend event
```

The HTTP/SSE endpoint catalog in the plan remains a **draft**. The added context operations are RPC methods such as `contexts.list`, `contexts.segments`, `contexts.rename`, `contexts.confirm`, `contexts.merge`, `segments.move`, and `contexts.refresh`; these are not implemented REST routes from that catalog.

The integrated server uses a bounded request executor. `llm.py` loads the model once and serializes inference with a lock. A recorder file lock prevents two integrated backend processes from writing duplicate observations to the same database on platforms with `flock`.

These are useful concurrency safeguards, but **not the planned shared priority job queue**: there is no complete chat-first scheduling, persistent job lifecycle, cooperative cancellation, or resource-budget policy. `ContextJob` has its own worker. The recorder lock also has no equivalent implementation on Windows.

## 11. Verification performed for this review

Tests were run from an isolated snapshot of the pinned commit under `/tmp/core-recep-review`, using the existing backend virtual environment. No model downloads were initiated and no live collectors were started against user history.

- Initial focused check: 26 Python tests discovered; **25 passed, one skipped** because the Qwen GGUF was absent from the isolated snapshot. Covered context grouping/user edits, migration preservation, RAG orchestration, and lazy LLM wrapping.
- Browser-extension suite: **89 passed**, including YouTube viewing and playlist tests. An initial snapshot lacked `manifest.json`; after fetching the complete file set the suite passed. That setup issue was not a defect in Recep's branch.
- Expanded focused Python run: **73 tests discovered, 64 passed, nine skipped**. It covered window-span rules, media-span rules, context processing, migrations, RAG orchestration, LLM wrapping, and activity classification. Skips include platform-specific/model-dependent checks. These 73 include the earlier focused tests; the counts are not additive.
- Frontend TypeScript check: **`tsc --noEmit` passed** against the isolated Recep source using the existing frontend dependencies.
- A broader Python run that included browser/server tests stopped making progress and was interrupted. It is not counted as a completed suite, and its cause was not diagnosed in this review. No claim is made that the full Python suite passes here.

Recep's latest commit claims 146 passing Python tests. That historical claim is separate from the checks independently run here. Automated tests with fake embeddings/generation establish control-flow behavior, not real-world classification accuracy, OCR quality, or grounded-answer reliability. macOS capture and the complete Tauri desktop were not exercised interactively in this Linux review.

## 12. The road after these commits

Recommended order; these are recommendations, not additional work performed by this review:

1. **Agree on the architecture changes.** Decide whether to adopt the rule/embedding context pipeline, provisional context creation, and visible Contexts UI. Reconcile these with our earlier product and classifier decisions.
2. **Validate compatibility on Linux.** Adapt AT-SPI evidence into the integrated intake/server flow, define Linux span/idle behavior and media support, and test alongside browser/file observations without duplicates.
3. **Reconcile communication with the draft API.** Keep or deliberately replace stdin/stdout; define concrete schemas, source references, errors, job IDs, cancellation, actual streaming, and persisted conversations. Extend the launched server rather than only its older sibling.
4. **Finish capture controls.** Implement tracked roots, `.coreignore`/`.gitignore`, reconciliation after exclusions, and clear stop-tracking behavior.
5. **Connect existing screens to durable services.** Notes must become real managed files; reminders need backend storage/scheduling and missed-delivery handling. Virtual directories need real folder membership and edit/undo operations.
6. **Evaluate model quality.** Use a reproducible synthetic/labeled set for context assignment and grounded RAG. Compare multilingual embeddings; changing the embedding space requires index/centroid versioning and rebuilding affected data rather than mixing old/new vectors.
7. **Implement shared scheduling.** Build on the existing locks/executor, adding chat priority, controlled background jobs, cancellation, progress, and resource budgets.
8. **Add LLM tools and outputs.** Retrieve browser and segment/context evidence as well as file passages; validate generated artifacts, organization/link proposals, and reminder drafts with source references and user controls.
9. **Run end-to-end tests.** Cover real capture, edits/deletions/restarts, database migration, retrieval, chat, user corrections, queue contention, and reminder delivery. Add Ollama/MCP only after the core flow is stable.

The most useful next step is **an explicit decision about the new context pipeline followed by Linux integration and evaluation**, rather than rebuilding the UI or RAG module from scratch. There is substantial reusable work here, but the presence of a screen should not mark its corresponding backend roadmap phase complete.
