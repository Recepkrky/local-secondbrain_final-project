# Core — Main Implementation Plan

This document records the agreed roadmap. Checkboxes represent work to verify or complete, not a claim that every component is missing. Reuse and adapt existing modules before adding replacements. Each phase should leave a working, testable application.

## 1. Restore database and application compatibility

- [ ] Audit the current database schema against collector, indexing, server, and retrieval code.
- [ ] Resolve outdated model names, imports, queries, and relationships left by the schema changes.
- [ ] Verify migrations preserve existing data and provide a backup/recovery path.
- [ ] Confirm the backend starts and the existing acquisition and indexing paths still work.

## 2. Design the frontend–backend communication contract

**Draft v0.1:** The supplied endpoint catalog is preserved in [Appendix A](#appendix-a--api-endpoint-design-draft-v01). It is a suitable initial resource/operation design, not a finalized wire contract or implemented API. The review items below must be resolved before implementation.

- [ ] Inspect and build on the existing Tauri/Rust–Python stdin/stdout bridge. Keep the browser extension's HTTP ingestion path distinct.
- [ ] Define requests, responses, identifiers, validation, errors, and compatibility/versioning rules.
- [ ] Define streaming chat responses, background job progress, cancellation, and completion notifications.
- [ ] Cover notes, resources, virtual directories, file connections, generated artifacts, reminders, calendar operations, settings, and future tool/plugin management.
- [ ] Define how users inspect, edit, and undo automatic organization and connections.
- [ ] Make database adjustments where the agreed contract requires them; avoid unrelated schema expansion.
- [ ] Separate internal context/segment processing from user-facing resources and features.

### Draft v0.1 review items

- [ ] **Transport:** The catalog proposes HTTP `/api/v1` routes and SSE, while the desktop currently uses JSON lines over stdin/stdout and Tauri events. Decide whether to map the same operations/events onto the existing bridge or deliberately introduce desktop HTTP/SSE. This draft does not authorize a transport migration. Browser ingestion remains separate.
- [ ] **Ignore rules:** Extend tracked-root behavior to include `.coreignore`, optional `.gitignore`, default exclusions, and reconciliation after rule changes. Missing ignore files must not block registration.
- [ ] **Concrete contract:** Specify request/response schemas, error codes, pagination and graph snapshot behavior, version-conflict responses, idempotency for retried creates/jobs/messages, event envelopes, replay limits, and cancellation outcomes.
- [ ] **Resource coverage:** Define how search, source references, artifacts, and tools access captured browser resources as well as local files; the current catalog is primarily file-oriented. This does not require exposing raw internal activities or segments.
- [ ] **Project model:** Reconcile the proposed project-to-multiple-roots relationship, nested roots, and project assignment rules with the current database before changing it.
- [ ] **Undo and organization:** Specify reversible folder/link changes, provenance, and remembered rejected AI proposals. Include how automatic organization/linking is requested or scheduled; it is not listed among the draft's supported job types.
- [ ] **Artifact storage:** Confirm which generated files are editor-managed notes and how draft files, acceptance, deletion, indexing, and source versions interact. File-backed text is a proposal, not a universal requirement for every artifact type.
- [ ] **Availability and scope:** Distinguish untracked resources, missing originals, stale indexes, and retained history; define what remains retrievable after removing a tracked root.
- [ ] **Capability scope:** Treat keyword/hybrid search, graph pagination, and other unimplemented capabilities as planned work. Return explicit unsupported-capability errors until they exist.
- [ ] **Local access and reminders:** Specify path validation and managed-file deletion limits; if HTTP is chosen, define loopback access/authentication and origin rules. Define notification delivery ownership, deduplication, and missed-reminder handling.
- [ ] **Later extensions:** Leave detailed Ollama/provider settings and MCP/plugin operations for their optional phases while keeping the contract extensible.

## 3. Implement capture controls and reliable indexing

### Project exclusion rules

- [ ] Implement optional project-level `.coreignore` files using familiar `.gitignore` syntax.
- [ ] Respect project `.gitignore` rules as well as Core-specific exclusions.
- [ ] Define precedence, nested rules, negation, and the relationship with default exclusions.
- [ ] Allow projects without either ignore file; use defaults and offer a nonblocking explanation.
- [ ] Support excluding expensive image/OCR directories such as `assets/` without requiring users to exclude them from Git.
- [ ] Decide how ignore-rule changes affect already indexed resources and how reconciliation runs.

### Reliability and user control

- [ ] Verify create, modify, delete, rename, and move handling without breaking the current indexing pipeline.
- [ ] Handle application restarts, interrupted indexing, stale results, and SQLite/FAISS consistency.
- [ ] Let users control tracked roots and captured resources and stop tracking them.
- [ ] Verify unchanged files avoid unnecessary parsing and embedding work.

## 4. Add the notes editor

- [ ] Create a text editor page for user notes.
- [ ] Save notes in the application's `core/` directory; define the exact location, file format, filenames, and save behavior before implementation.
- [ ] Integrate saved notes with file tracking and retrieval without creating duplicate resources.
- [ ] Define note creation, loading, editing, deletion, and unsaved-change behavior through the communication contract.

## 5. Evaluate the decision model with synthetic data

- [ ] Review the existing Activity, batch, classifier, and test-file pipeline; reuse and adapt it.
- [ ] Test the current ModernBERT ONNX decision model on synthetic activities and candidate contexts.
- [ ] Keep expected assignments out of model inputs and synthetic records out of real user history.
- [ ] Examine candidate scores, weak/ambiguous matches, unassigned results, and provisional thresholds.
- [ ] Include interruptions, returns to earlier work, brief meaningful task changes, long sessions, and idle periods.
- [ ] Measure classification quality, CPU/RAM use, and latency before deciding whether to replace the experimental model.

> 15 Dec 2026: ModernBERT leaves the main assignment path (see section 6).
> - With Qwen-named candidate contexts it assigned 0 of 8 segment summaries and 0 of 60 raw activities.
> - With the prototype's contexts (anchor names such as `kisisel-bellek`, real titles as descriptions):
>   - on segments it assigned 9 of 17, and 7 of those agreed with the rules + embedding pipeline; its top score matched the pipeline on 11 of 17 segments;
>   - on single activities it assigned 42 of 59, and 41 of those went to one context named after a video ("The Internet Is BREAKING…"). This included `kisisel-bellek: main.py` at 0.88: the NLI hypothesis reacts to the context's name rather than to the activity;
>   - it took 4.7 s for 17 segments × 6 contexts and 13.7 s for 59 activities, against milliseconds for centroid similarity.
> - It also cannot open contexts, so something else has to create them in any case.
>
> This evaluation stays, so the report can compare both approaches on the same synthetic set. Scoring ambiguous segments with ModernBERT as a second opinion is a possible later experiment.

## 6. Define and implement the context/segment flow

- [ ] Agree on the full acquisition → batching → decision → storage → retrieval flow before extending it.
- [ ] Adapt existing batching so new activities continue collecting while an immutable batch is processed.
- [ ] Define how the decision model supports segment assignment, boundaries, suspension, and resumption; validate this rather than assuming the existing context classifier already solves it.
- [ ] Keep batch boundaries independent of segment boundaries and exclude unrelated interruptions from segment content.
- [ ] Treat contexts as long-running goals and segments as episodes of work toward those goals.
- [ ] Evaluate prolonged computer idle time as a trigger for reviewing segments and assigning them to contexts.
- [ ] Define additional review triggers so context assignment does not depend entirely on idle periods.
- [ ] Define how unassigned activities/segments are reconsidered and establish retention/cleanup rules.
- [ ] Preserve access from segments and contexts to their underlying browser resources, file changes, and desktop activities.
- [ ] Reduce duplicate/noisy data and browser–desktop overlap while preserving meaningful task switches.

### Proposed flow (15 Dec 2026, Recep; to be confirmed with Hakan)

Contexts open automatically as *provisional*; the user confirms, renames, merges them, or moves segments between them. Assignment uses rules first and embeddings second. The local LLM only writes names and descriptions: its segment summaries invented details in the earlier experiment.

1. **Clean (rules, no model).**
   - Drop Core's own window, media player windows (music comes from `media_spans`), system apps, titles that say nothing ("New Tab", "YouTube"), and spans shorter than 5 s.
   - Normalize titles: notification counts, browser and profile suffixes, terminal spinners and window sizes, PDF page numbers.
   - A browser capture rewrites every window that shows the same page, adding the channel, repository, or subject, instead of being counted a second time.
   - A terminal title that appears under several folders (an agent's default session name) is not a topic.
2. **Sessions.** Any activity, including Core's own window, keeps a session open; 15 min without activity closes it.
3. **Segments = threads inside a session.**
   - Grouping: average-linkage clustering of item embeddings at 0.60, with a +0.10 bonus for pages on the same site used within 3 min of each other.
   - Anchor rule: one project folder, repository, document, or playlist stays in one thread.
   - Interleaving (A–B–A) is allowed. A thread needs 2 min to become a segment; shorter ones may join a context but never open one.
   - Items without a topic (a shell in the home folder) count toward time but not toward the centroid, and join the session's project thread.
   - Music joins the segment it played over.
4. **Contexts**, in time order:
   - (a) The segment's primary anchor (≥ 40% of its topical minutes) belongs to a context → assign.
   - (b) A different project folder, repository, or document is a different context; only the user merges those.
   - (c) Otherwise, if cosine to a context centroid is ≥ 0.70 and leads the runner-up by ≥ 0.03 → assign.
   - (d) Otherwise a segment of ≥ 10 min opens a provisional context.
   - (e) Otherwise the segment stays unassigned.
   - Unassigned segments are reconsidered on every run; those that resemble each other, or share an anchor, open a context together once they reach 10 min.
   - User decisions (`assignment_method = 'user'`) are never overwritten.
5. **Names.** A context with a project anchor takes the anchor's name. The local LLM names the rest from the titles only, and an embedding check rejects names that drift away from the items.
6. **Use.**
   - The Activity page groups by segment and context, with rename, merge, and move.
   - Chat answers "what did I do on X" from segment records, whose links lead back to the desktop activities, browser captures, and file events.

**Triggers and placement** (implemented in `backend/context`):
- The job runs at backend start, every 5 min, and on `contexts.refresh` (the app's "Update now"). A session counts as closed once 15 min pass without recorded activity, unless a window has been in focus since then: a span is recorded only when focus moves on. There is no shutdown run; the next start picks up where the last run stopped.
- It runs inside the one backend that holds the recorder lock. A run takes about 0.5 s on 5 days of history and uses no LLM, so it does not compete with chat (section 7 still applies to Qwen naming later).
- It replaces the separate `backend.activity.main live` worker; that worker and ModernBERT stay for the section 5 evaluation only.
- Contexts and segments show in the desktop app under Activity → Contexts: confirm, rename, merge, move a segment.

**Schema changes** (done in migration `context_flow_v3`, `backend/database/migrations.py`):
- `segments.context_id` is nullable, so unassigned segments can be stored.
- Segments also store:
  - `title`, the primary `anchor`, and `active_seconds`;
  - the embedding `centroid` (unit-length float32) and the model that produced it (`embedding_model`);
  - `assignment_method` (`rule | similarity | user`), `assignment_reason`, `assignment_scores`, and `assigned_at`.
- Context centroids are computed from their segments rather than stored, so they never go stale.
- The activity tables (`desktop_activities`, `browser_captures`, `file_events`) changed:
  - they drop `CHECK (segment_id IS NULL OR context_id IS NOT NULL)` and the composite foreign key `(segment_id, context_id) → segments(id, context_id)`;
  - their `assignment_method` also accepts `similarity`;
  - a row points to its segment, and the pipeline updates the row's `context_id` in the same transaction as the segment's.
- `contexts.status` is `provisional | active | archived` (other values become `active`), and the new `contexts.name_source` (`anchor | model | user`) records who chose the name. Only a user's name is never replaced automatically.
- SQLite cannot drop a constraint in place, so the migration rebuilds these five tables with foreign keys off, inside one transaction. It compares row counts, runs `foreign_key_check`, and rolls back on any mismatch.

**Read-only prototype on the real database** (745 desktop rows, 38 browser captures, 6 file events, 15 media spans over 5 days):
- 454 items formed 15 sessions, 19 segments, and 6 provisional contexts; 91% of the kept minutes ended up in a context.
- Project work separated correctly: `kisisel-bellek` (111 min over 5 days), an optimization homework, and the `bitirme` folder.
- Web-only interests were weaker. bge-small-en scores same-topic title pairs at a median of 0.59 and cross-topic pairs at 0.48 (90th percentile 0.58), and Turkish titles look alike regardless of topic, so LinkedIn browsing joined a context of military videos.
- Next step: compare a multilingual embedding model, which would also help Turkish retrieval in chat.

## 7. Implement a shared job queue

- [ ] Coordinate user chat, background classification, and LLM jobs through a shared scheduling policy.
- [ ] Prioritize user chat and define concurrency, CPU/RAM limits, and background processing budgets.
- [ ] Define cancellation, failures, retries, shutdown, and recovery behavior for queued and running jobs.
- [ ] Explicitly distinguish priority from interruption: a high-priority job does not automatically stop inference already running.
- [ ] Run inference only when work exists and avoid unnecessary model reloads.

## 8. Implement LLM tools and user outputs

> 18 Dec 2026: the local LLM is now Gemma 4 E2B (QAT, 2.62 GB) on the Mac GPU instead of Qwen3.5-2B on
> the CPU: 13 of 13 test questions right instead of 9, about 1 s per answer instead of 6.5 s
> (`backend/AI/README.md`, "Model choice").

- [ ] Reuse the existing local LLM module and connect it to the shared queue and communication contract.
- [ ] Provide tools for retrieving supporting resources and performing explicitly supported actions, including web search where appropriate.
- [ ] Define tool inputs, validated outputs, execution limits, and approval requirements for actions that need user consent.
- [ ] Generate artifacts, summaries, suggested tasks, and reminders grounded in captured resources.
- [ ] Implement semantic organization and linking using retrieval evidence, validated proposals, and inspect/edit/undo controls.
- [ ] Preserve source references so users can inspect the evidence behind generated outputs.
- [ ] Store reminders and expose them on a calendar page.
- [ ] Decide reminder behavior when Core is closed or the computer was off at the scheduled time, including missed-reminder handling.

## 9. Build the Tauri interface using the approved design

- [ ] Keep the approved standalone design as the visual reference and implement it in the Tauri frontend.
- [ ] Build the main chat page with the second-brain orb and approved menu treatment.
- [ ] Add the notes editor, virtual directories, resources/connections, generated outputs, reminders/calendar, and required settings screens.
- [ ] Connect screens to real backend operations and streamed progress instead of dummy data.
- [ ] Include useful loading, empty, error, cancellation, and recovery states.
- [ ] Keep internal activity classification and segment processing out of the main user-facing interface.

## 10. Run end-to-end tests

- [ ] Test capture → parsing → chunking → embeddings → retrieval → LLM response with supporting sources.
- [ ] Test browser ingestion, desktop activity ingestion, synthetic decision-model evaluation, and context/segment processing.
- [ ] Test notes saved under `core/`, ignore rules, modifications, deletions, moves, restarts, and interrupted work.
- [ ] Test chat priority under background load, cancellation, tool failures, generated artifacts, reminders, and calendar behavior.
- [ ] Verify user edits/undo, capture controls, data persistence, and migration behavior.
- [ ] Record practical quality, latency, CPU/RAM, and retrieval results; resolve blocking issues before optional extensions.

## 11. Optional but important extensions

### User-selected models through Ollama

- [ ] Add an optional Ollama integration so users can choose another local LLM.
- [ ] Define configuration, availability checks, model capabilities, streaming, and tool support while preserving the default local-model path.
- [ ] Route Ollama jobs through the same scheduling and application contracts.

### MCP client and plugins page

- [ ] Implement an MCP client for exposing compatible tools to the LLM.
- [ ] Let users install/configure, enable, and disable MCP integrations from a plugins page.
- [ ] Define permissions, credentials handling, connection failures, and tool execution limits.
- [ ] Reuse the shared tool and queue architecture instead of creating a separate execution path.

## Working rules

- This is a roadmap, not authorization to implement every phase at once.
- Before each phase, inspect what already exists and agree on unresolved architectural choices.
- Keep changes focused on the current phase and verify its behavior before moving on.
- Update this checklist as work is actually completed; do not mark planned behavior as implemented.

## Appendix A — API endpoint design, draft v0.1

Source: user-supplied `Core_API_Endpoint_Tasarimi(1).md`. The catalog below is preserved as a proposed first version. Its HTTP/SSE wording and other design choices remain subject to the Phase 2 review items above. It describes future operations, not the current implementation; preserving it does not approve every proposed feature for immediate implementation.

This document describes the proposed endpoints between Core’s frontend and backend. It is a design reference, not a statement that every endpoint is already implemented.

### General conventions

- **All endpoints start with `/api/v1`.** The tables omit this prefix for readability. For example, `/files` means `/api/v1/files`.
- `{id}` identifies the resource being accessed. `{file_id}` identifies a file.
- Data is exchanged as JSON, except for file uploads, original file downloads, and the live event stream.
- List endpoints support pagination through `limit` and `cursor`. Filters are supplied as query parameters.
- Timestamps include a time zone; backend responses use UTC.
- Virtual folders organize files without moving them on disk.
- Editor notes are real Markdown files stored in the configured Core directory. A note’s ID is its file ID.
- An **artifact** is a persistent AI output, such as a generated note, summary, or recommendation. A **job** is the background operation that produces or updates something.
- Text artifacts reference their underlying files through `file_id`; their full content is not duplicated in SQLite.

### 1. Tracked directories

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/tracked-roots` | List the physical directories currently being watched, including their paths, classifications, and project associations. |
| POST | `/tracked-roots` | Register a directory for monitoring and start its initial scan. Accept its path, classification, and optional project association. Apply the project’s Git ignore rules and explicitly exclude `.git`. |
| PATCH | `/tracked-roots/{id}` | Change a tracked directory’s classification or project association. Physical files stay in place. Register a new root to track a different path. |
| DELETE | `/tracked-roots/{id}` | Stop tracking the directory. Do not delete its physical files. Files no longer covered by any tracked root or the Core directory leave the active search and graph scope. |

A tracked root can represent a project, a collection of independent files, or a container of multiple projects. A registered root is tracked; no separate `enabled` field is needed.

### 2. Projects

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/projects` | List projects for selection, navigation, and filtering. |
| POST | `/projects` | Create a project record with a name and optional description. Directory tracking is configured separately. |
| GET | `/projects/{id}` | Retrieve a project’s details and associated tracked directory IDs. |
| PATCH | `/projects/{id}` | Update the project’s name or description. |
| DELETE | `/projects/{id}` | Remove the project record and clear its associations without deleting files. Associated tracked roots remain watched as collections. |

One project may have multiple tracked directories. A project record is separate from a physical folder or a virtual folder.

### 3. Files and imports

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/files` | List files in the active tracking scope. Support filtering by project, virtual folder, filename, and indexing status. |
| GET | `/files/{id}` | Retrieve file metadata, including its name, path, type, availability, version, and indexing status. |
| GET | `/files/{id}/content` | Retrieve extracted text for preview or the original file. Use `representation=text` or `representation=original`. Text previews can be limited to a section or range. |
| GET | `/files/{id}/links` | Retrieve the files directly connected to the selected file, together with relationship types, explanations, and link IDs. |
| POST | `/imports` | Upload a file into Core’s managed directory and register it for normal file processing. Return its file information and indexing job ID. |

Import completion means the file was saved, not that embedding and indexing have finished. Retrieving links reads existing relationships; it does not invoke AI on each request. Opening a file in the user’s default application belongs to the desktop integration layer.

### 4. Virtual folders

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/folders` | List virtual folders. Filter by parent folder or project when needed. Use `parent_id=root` for top-level folders. |
| POST | `/folders` | Create a virtual folder with a name and optional parent or project association. |
| GET | `/folders/{id}` | Retrieve the folder’s details, parent ID, and direct file count. |
| PATCH | `/folders/{id}` | Rename the folder or change its parent or project association. |
| DELETE | `/folders/{id}` | Remove the virtual folder and its file memberships while preserving physical files. Move or remove child folders first. |
| GET | `/folders/{id}/files` | List files directly assigned to the virtual folder. Descendant folders are browsed separately. |
| PUT | `/folders/{id}/files/{file_id}` | Add a file to the virtual folder. Repeating the operation does not create duplicate membership. |
| DELETE | `/folders/{id}/files/{file_id}` | Remove a file from this virtual folder without deleting the file or its memberships in other folders. |

The API supports manual organization even if the initial UI only displays AI-generated organization. A file can belong to multiple virtual folders.

### 5. File relationships and network

| Method | Endpoint      | Purpose                                                                                                                                                                                                |
| ------ | ------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| GET    | `/links`      | List stored file relationships, optionally filtered by file, project, relationship type, or status.                                                                                                    |
| POST   | `/links`      | Create a manual relationship between two files, including its type, direction, and optional explanation.                                                                                               |
| PATCH  | `/links/{id}` | Update a relationship’s explanation or mark it as active or rejected. Rejecting an AI suggestion preserves the user’s decision.                                                                        |
| DELETE | `/links/{id}` | Remove a relationship without deleting either file.                                                                                                                                                    |
| GET    | `/graph`      | Retrieve file nodes and active relationship edges for the network view. Include unconnected files. Optionally filter by project or request a selected file’s neighborhood using `file_id` and `depth`. |

The graph response contains `nodes` and `edges`. Nodes come from the file collection, so files without links are still visible. Large graphs can be retrieved across pages using a consistent snapshot; the frontend merges nodes and edges by ID. These endpoints use stored links and do not require NetworkX or a fresh AI call for each request.

### 6. Note editor

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/notes` | List Markdown notes managed by the Core editor. Support title and project filters. |
| POST | `/notes` | Create a Markdown note in the Core directory using the supplied title and content. |
| GET | `/notes/{id}` | Read the note’s current title, content, project association, and version from its underlying file. |
| PATCH | `/notes/{id}` | Save changes to the note’s title, content, or project association. Include `expected_version` to prevent overwriting changes made outside the editor. |
| DELETE | `/notes/{id}` | Delete the managed note’s physical file. Include its current version so a newer revision is not accidentally deleted. |

The file watcher processes saved notes through the existing parsing, embedding, and linking pipeline. Saving a note and finishing its indexing are separate operations. If a note changes externally, the frontend should retain unsaved editor content and let the user reconcile the changes.

### 7. AI-generated artifacts

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/artifacts` | List AI-generated notes, summaries, and recommendations. Filter by type, status, project, or source file. |
| GET | `/artifacts/{id}` | Retrieve the output’s title, type, content, underlying file ID, source references, status, and generation job ID. |
| PATCH | `/artifacts/{id}` | Accept a draft by marking it saved, or archive an output. Editable note content is changed through `/notes/{file_id}`. |
| DELETE | `/artifacts/{id}` | Remove the artifact record while keeping its underlying file. Deleting a note file is a separate explicit operation. |

Request new AI outputs through `POST /jobs`. Background-generated outputs appear through the same artifact endpoints. Artifacts use `draft`, `saved`, or `archived` status. Source references should indicate when supporting files have changed or become unavailable.

### 8. Reminders

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/reminders` | List user-created reminders and AI-generated reminder drafts. Filter by status, origin, project, or scheduled time range. |
| POST | `/reminders` | Create a user reminder with a title, scheduled time, and time zone. Optionally associate a description, project, and source references. |
| GET | `/reminders/{id}` | Retrieve the reminder’s details, schedule, origin, status, delivery time, completion time, and sources. |
| PATCH | `/reminders/{id}` | Edit a reminder, accept an AI draft, reschedule it, mark it completed, or cancel it. |
| DELETE | `/reminders/{id}` | Delete the reminder and remove any pending delivery. Use cancellation instead when its history should remain. |

AI reminder suggestions start as drafts and do not trigger notifications until scheduled. A valid scheduled time is required when accepting a draft. Reminder delivery and task completion are separate events. This initial design supports one-time reminders; recurring schedules need an additional specification.

The backend manages scheduling and the desktop layer displays notifications. Showing a notification while the application is fully closed requires operating-system integration beyond this API.

### 9. Conversations and messages

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/conversations` | List conversations, ordered by recent activity. |
| POST | `/conversations` | Create a conversation with an optional title and project association. |
| GET | `/conversations/{id}` | Retrieve conversation details and the active response job ID, if any. |
| PATCH | `/conversations/{id}` | Update the conversation’s title or project scope for subsequent messages. |
| DELETE | `/conversations/{id}` | Delete the conversation and message history. Cancel any active response job first. Referenced files and artifacts remain. |
| GET | `/conversations/{id}/messages` | Retrieve the message history, including answer content, generation state, and source references. |
| POST | `/conversations/{id}/messages` | Submit a user message and start response generation. Return the user message ID, assistant message ID, and job ID. Optionally attach existing file IDs. |

The live event stream delivers answer fragments. The message endpoint remains the source for the saved answer after completion or reconnection. Only one response generation is active per conversation in this initial design.

### 10. Search

| Method | Endpoint | Purpose |
| --- | --- | --- |
| POST | `/search` | Search files, notes, artifacts, or all supported content. Accept a query, search mode, optional project or folder filters, and a result limit. Return relevant passages with source IDs, locations, and scores. |

Supported modes are semantic, keyword, and hybrid. Search retrieves evidence without generating an LLM answer. Answer generation happens through conversations. Results pointing to the same underlying file passage should be deduplicated.

### 11. Background jobs

| Method | Endpoint | Purpose |
| --- | --- | --- |
| POST | `/jobs` | Request a supported background operation such as generating a note, summarizing files, producing recommendations, suggesting reminders, or reindexing sources. Return a job ID immediately. |
| GET | `/jobs` | List user-visible active and recent jobs, optionally filtered by type or state. |
| GET | `/jobs/{id}` | Retrieve a job’s state, current stage, progress when measurable, error information, and resulting resource IDs. |
| PATCH | `/jobs/{id}` | Request cancellation using `cancellation_requested=true`. A running operation may need to reach a safe stopping point before cancellation completes. |

#### Supported job types

| Type | Input | Result |
| --- | --- | --- |
| `generate_note` | Source file IDs and an optional instruction/project | Artifact and note file IDs |
| `summarize` | Source file IDs and an optional instruction/project | Summary artifact and file IDs |
| `recommend` | A project ID or query, plus optional source files | Recommendation artifact and file IDs |
| `suggest_reminders` | Source file IDs and optional instructions/project | Draft reminder IDs |
| `reindex` | File IDs or a tracked root ID | Processed file IDs and indexing outcome counts |

Jobs move through queued, running, and completed, failed, or cancelled states. Their results point to permanent resources rather than duplicating those resources. The backend decides scheduling and priority. Conversation response jobs are created through message submission.

### 12. Settings and system state

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/settings` | Retrieve user-facing settings such as the system prompt, language, notification preference, and configured Core directory. |
| PATCH | `/settings` | Update supported settings. Include `expected_version` to avoid overwriting concurrent changes. System prompt changes apply to subsequent AI jobs. |
| GET | `/health` | Check whether the backend API process is reachable. |
| GET | `/system/status` | Retrieve current collector connections, model loading/readiness and activity, indexing progress, queue state, and service errors. |

The Core directory is read-only in this initial settings contract; moving it requires a dedicated migration process. API secrets are not included in settings responses. A model being loaded and a model actively running inference are reported separately.

### 13. Live updates

| Method | Endpoint | Purpose |
| --- | --- | --- |
| GET | `/events` | Subscribe to a Server-Sent Events stream for live updates, including background progress, generated content, reminder delivery, and chat response fragments. |

#### Events sent to the frontend

| Event | Purpose |
| --- | --- |
| `file.created`, `file.updated`, `file.deleted` | Refresh affected file lists, editor content, or previews. |
| `folders.updated` | Refresh virtual folder organization. |
| `links.updated` | Refresh related-file lists and the network view. |
| `artifact.created`, `artifact.updated`, `artifact.deleted` | Update AI output views. |
| `reminder.created`, `reminder.updated`, `reminder.deleted` | Update reminder lists and details. |
| `reminder.due` | Display a reminder notification, deduplicated using its delivery ID. |
| `job.progress`, `job.completed`, `job.failed`, `job.cancelled` | Update background operation status. |
| `message.delta` | Append a generated text fragment to the appropriate assistant message. |
| `message.completed` | Retrieve the saved final answer. |
| `system.status_changed` | Update service and model status indicators. |
| `resync_required` | Reload current state through the regular endpoints when missed events cannot be replayed. |

Events identify the affected resource. The frontend retrieves full updated details through its normal endpoint when needed. Reconnection can use the last event ID; repeated events must be deduplicated. The stream carries backend updates, while user commands use the regular API.

### Important boundaries

- Removing a virtual folder, membership, relationship, project, or tracked root does not delete physical files.
- Deleting a managed note does delete its file; removing an artifact record alone does not.
- There is no general endpoint for deleting arbitrary user files in this design.
- Contexts, segments, batches, and individual classification operations remain internal. The frontend receives their useful outputs and overall status.
- Browser-extension event ingestion is a separate collector connection, not part of this frontend endpoint catalog.
