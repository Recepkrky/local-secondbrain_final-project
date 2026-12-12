# Core database: implemented source-specific schema

Updated: 12 December 2026. Source: `backend/database/main.py`.

This document describes the **database-only schema change**. The extra collector, classifier, server, and test integrations were reverted at the user's request. Only the models, migration, and independent database diagram remain changed.

**Compatibility:** the restored application code still imports the old ORM `Activity` and `BrowserReceipt` names. It has not been adapted to the new schema, so runtime integration is pending. The schema provides separate storage for desktop observations, file events, browser captures, and media intervals; it does not mean the old collectors currently write to those new tables.

There are **13 domain tables**, plus the internal `core_schema_version` migration marker. A migrated database with existing history can also contain read-only-by-convention `legacy_*` archive tables. These preserve original records; they are not used by normal collectors or classification.

Linux and macOS use the same tables. Each installation retains its own local database. Missing OS-specific information remains null or absent from JSON.

## 1. Semantic containers and separate source records

| Level | Responsibility |
|---|---|
| `contexts` | Long-running goals or areas of work. |
| `segments` | Working episodes within a context. |
| `desktop_activities` | AT-SPI/Linux or macOS accessibility information only. |
| `file_events` | File-change observations and indexing outcomes. |
| `browser_captures` | Browser capture occurrences and delivery deduplication; content lives in `browser_resources`. |
| `media_spans` | Completed playback intervals. |

Desktop activities, file events, and browser captures have both `context_id` and `segment_id`. The context records a semantic decision; the segment records episode membership. A context can be assigned before an episode is selected. When both are present, a composite FK and check constraint require the segment to belong to that context.

A null context or segment is an unresolved/unassigned association, not an actual “Uncategorized” container. Time overlap alone does not prove semantic relevance.

Example: a desktop PDF-reading interval, a Markdown file-change event, and a browser paper capture can all refer to context 7 and segment 12, without storing all three in the desktop table.

The foreign keys allow future queries to gather source observations and linked resources for a segment or context. A query must also include context-assigned observations with no segment yet. No new evidence-retrieval service is retained in this database-only change.

Automatic segment lifecycle, summaries, and application methods for updating memberships remain future work. The database constraints validate memberships stored through future writers.

## 2. Reading the schema and table overview

- **PK:** primary key identifying a row.
- **FK:** foreign key referencing another row.
- **Nullable:** may contain `NULL`.
- **Composite PK:** several columns together identify a row.
- **JSON:** structured data; entries inside it are not automatically foreign keys.

SQLAlchemy maps Python strings, integers, datetimes, and dictionaries/lists to text, integer, date/time, and JSON columns. SQLite foreign-key enforcement is enabled for SQLAlchemy connections. Datetimes are normalized to UTC at intake/migration and serialization; SQLite may load them without a timezone object, so readers restore the UTC convention.

| Table | One row represents |
|---|---|
| `projects` | Registered physical project directory |
| `files` | Tracked local file |
| `chunks` | Indexed source-location metadata |
| `virtualfolders` | Virtual organization category |
| `virtualfolderfiles` | Membership between an existing file and category |
| `links` | Directed connection between files |
| `browser_resources` | Current browser item state or individual browser event |
| `browser_captures` | Accepted browser delivery and its assignment metadata |
| `contexts` | Long-running semantic container |
| `segments` | Episode within a context |
| `desktop_activities` | Desktop accessibility observation/interval |
| `file_events` | File-change observation |
| `media_spans` | Completed playback interval |

## 3. `projects`: physical project directories

Example: `/home/ali/projects/core` is registered as the project “Core”. This describes a real directory, not an AI-generated category.

| Attribute | Type | Nullable? | Purpose / constraint |
|---|---|---|---|
| `id` | `int` | No | Primary key. |
| `name` | `str` | No | Human-readable project name. Not constrained to be unique. |
| `root_path` | `str` | No | Project directory path. Unique. |

One project can be referenced by many files and many contexts. Neither association requires the project to already have any children.

`database/projects.py` chooses the most specific registered ancestor directory for a file. Registering a project does not itself add another directory to the file watcher.

## 4. `files`: tracked local files

A row identifies an actual file by its path and content hash. It does not store the file's full content.

| Attribute | Type | Nullable? | Purpose / constraint |
|---|---|---|---|
| `id` | `int` | No | Primary key. Used as the file-vector ID in FAISS. |
| `path` | `str` | No | Source file path. Unique. |
| `hash` | `str` | No | SHA-256 content hash used to detect changes and reject outdated indexing results. |
| `project_id` | `int` | Yes | FK to `projects.id`. Null when the file is outside registered projects. |
| `index_status` | `str` | No | Indexing state; default `pending`. Code uses `pending`, `processing`, `indexed`, and `failed`. |
| `last_error` | `str` | Yes | Last indexing failure or invalidation explanation. |

The state names are application conventions, not a database enum constraint. IDs are configured with SQLite autoincrement to avoid reusing deleted identities that may have appeared in saved indexes.

A file can have multiple chunks, virtual-folder memberships, incoming links, outgoing links, and file-change event references.

## 5. `chunks`: indexed source locations

A row records where a chunk came from so retrieval can reconstruct its text from the original document.

| Attribute | Type | Nullable? | Purpose / constraint |
|---|---|---|---|
| `id` | `int` | No | Primary key. Used as the chunk-vector ID in FAISS. |
| `file_id` | `int` | No | FK to `files.id`. Identifies the source file. |
| `chunk_index` | `int` | No | Zero-based position among that file's chunks. |
| `page` | `int` | Yes | Source page number where supplied by the parser; PDF pages are one-based. |
| `heading` | `str` | Yes | Heading associated with the source section. |
| `section_index` | `int` | Yes | Zero-based index into the parsed document's section list. |
| `start_char` | `int` | Yes | Inclusive character offset within that section's text. |
| `end_char` | `int` | Yes | Exclusive character offset within that section's text. |

The pair `(file_id, chunk_index)` is unique. Each chunk references one file; a file can have zero or more chunks.

**Chunk text and embedding vectors are not stored in this table.** Vectors are stored in FAISS. Retrieval reparses the original file and uses the recorded section and offsets. The location columns remain nullable for compatibility with older records, but retrieval rejects missing or inconsistent locations.

## 6. `virtualfolders`: virtual categories

Examples: “Graduation project”, “AI reading”, or “Research”. These do not have to correspond to directories on disk.

| Attribute | Type | Nullable? | Purpose / constraint |
|---|---|---|---|
| `id` | `int` | No | Primary key. |
| `name` | `str` | No | Display name. Not constrained to be unique. |

The current table has no disk path, parent-folder field, or hierarchy. This table matches the current schema; automatic virtual-folder organization is not implemented.

## 7. `virtualfolderfiles`: connecting folders to normal files

**This table contains no additional files and no copies of file records.** Each row is only a connection between a row in `virtualfolders` and a row in `files`.

| Attribute | Type | Nullable? | Purpose / constraint |
|---|---|---|---|
| `folder_id` | `int` | No | FK to `virtualfolders.id`; first part of the composite PK. |
| `file_id` | `int` | No | FK to `files.id`; second part of the composite PK. |

There is no separate `id`, path, hash, or content column. The pair `(folder_id, file_id)` is the primary key, so the same membership cannot be inserted twice.

### Why this table exists

Suppose there is one file:

| `files.id` | `files.path` |
|---|---|
| 42 | `/home/ali/research.pdf` |

And two virtual folders:

| `virtualfolders.id` | `virtualfolders.name` |
|---|---|
| 1 | Graduation project |
| 2 | AI reading |

These two membership rows display that same file in both folders:

| `folder_id` | `file_id` |
|---|---|
| 1 | 42 |
| 2 | 42 |

There is still only one physical file and one row in `files`. Removing a membership would remove that category association; it does not mean deleting the physical file.

### The simpler alternative

If the product rule becomes **“each file may belong to at most one virtual folder”**, a nullable `virtual_folder_id` in `files` is sufficient, and this membership table could be removed through a migration.

If files may appear in several virtual folders, keep the membership table. A foreign-key column on `files` can reference only one folder at a time. This document explains the current many-to-many structure; it does not decide or implement a change to that product rule.

## 8. `links`: relationships between files

| Attribute | Type | Nullable? | Purpose / constraint |
|---|---|---|---|
| `source_id` | `int` | No | FK to `files.id`; source endpoint and part of the composite PK. |
| `target_id` | `int` | No | FK to `files.id`; target endpoint and part of the composite PK. |

Example: `(42, 75)` connects file 42 to file 75. The pair is unique. The table does not store duplicate file content, vectors, a similarity score, a connection reason, or a relationship type.

Connections are directed: `(42, 75)` and `(75, 42)` are different rows. The schema does not prohibit a self-link. A file can have zero or many connections in each direction.

The table is implemented, but automatic semantic link generation and a NetworkX graph-management layer are not implemented in the backend.

## 9. `browser_resources`: browser items and events

This table stores meaningful content captured by the extension. Its two record categories have different identity behavior:

- **Item:** an entity with a current state, such as an article. A new accepted snapshot of the same item updates its existing resource row.
- **Event:** something that happened, such as saving a video to Watch Later. A different event ID creates a different resource row.

| Attribute | Type | Nullable? | Purpose / constraint |
|---|---|---|---|
| `id` | `int` | No | Database primary key. |
| `identity_key` | `str` | No | Unique storage key: `item:{itemId}` or `event:{id}`. Determines update versus insertion. |
| `event_id` | `str` | No | Unique browser delivery ID associated with the stored snapshot/event. Replaced when an item accepts a newer snapshot. |
| `item_id` | `str` | Yes | Stable browser item identity. Indexed, but not individually declared unique. Browser validation requires it for items. |
| `schema_version` | `int` | No | Browser message format version; default `1`. |
| `main_type` | `str` | No | Database constraint permits only `item` or `event`. |
| `adapter` | `str` | No | Collector name, for example `gmail`, `youtube`, or `arxiv`. |
| `type` | `str` | No | Specific action/resource type, for example `article_viewed`. |
| `occurred_at` | `datetime` | No | When the browser capture occurred. |
| `url` | `str` | No | Captured resource/page URL. |
| `title` | `str` | No | Captured title. |
| `data` | `dict` / JSON | No | Adapter-specific content such as an abstract, article text, or email fields. |
| `created_at` | `datetime` | No | Resource creation time, supplied by a UTC clock default. |
| `updated_at` | `datetime` | No | Last accepted snapshot update time. |

An old item snapshot does not overwrite a newer stored snapshot. Repeated delivery is handled by `browser_captures`, which also preserves the captured snapshot and its segment assignment.

Browser resources currently do not have virtual-folder membership or file-link FKs. `virtualfolderfiles` and `links` reference local `files` only. Displaying browser resources in those same organization structures would require a further schema decision; it is not implied by this diagram.

## 10. `browser_captures`: capture occurrences and deduplication

This replaces the old `browser_receipts` table. A resource has current content; a capture records an accepted occurrence referring to that resource. Different captures can belong to different contexts/segments without duplicating the resource row.

| Attribute | Type | Nullable? | Purpose |
|---|---|---|---|
| `id` | `str` | No | PK: original browser delivery UUID. |
| `resource_id` | `int` | No | FK to `browser_resources.id`. |
| `occurred_at` | `datetime` | No | Browser capture time. |
| `received_at` | `datetime` | No | Backend receipt time. |
| `payload_hash` | `str` | No | Hash of the complete validated incoming message. |
| `data` | `dict` / JSON | No | Capture metadata: adapter, type, original URL/title, schema version, item identity, etc. **Excludes the incoming content `data` field.** |

Assignment columns from Section 13 are also present.

Same delivery ID/hash returns a duplicate acknowledgement. Reusing an ID with different content is rejected. A new delivery for the same item creates a capture, and updates the resource only when its timestamp is not older than the current state.

This implementation deliberately does **not** preserve a complete content snapshot per new capture. An older segment accesses the resource's latest captured body. Its capture still retains the original title/URL/time. A future classifier adapter can combine that metadata with current resource content; this does not reconstruct historical content.

Original full browser payloads that already existed in generic activity history are retained in migration archives. The migration does not fabricate missing historical snapshots.

## 11. `contexts`: long-running goals

| Attribute | Type | Nullable? | Purpose |
|---|---|---|---|
| `id` | `int` | No | PK. |
| `name` | `str` | No | Human-readable name used by classification. |
| `description` | `str` | No | Context description; default empty string. |
| `working_summary` | `str` | Yes | Stored context summary, if supplied. |
| `status` | `str` | No | State label; default `active`. No enum restriction currently. |
| `project_id` | `int` | Yes | FK to a physical project. |
| `created_at` | `datetime` | No | Creation time. |
| `updated_at` | `datetime` | No | Stored update timestamp. Its default initializes it; writers must refresh it after later updates. |

A context can have multiple segments and direct source assignments. It is not an application, a virtual folder, or necessarily one physical project. Automatic context creation and working-summary generation are not implemented.

## 12. `segments`: working episodes

| Attribute | Type | Nullable? | Purpose |
|---|---|---|---|
| `id` | `int` | No | PK. |
| `context_id` | `int` | No | FK to `contexts.id`. |
| `started_at` | `datetime` | No | Episode start. |
| `ended_at` | `datetime` | Yes | Episode end. |
| `status` | `str` | No | `active`, `suspended`, or `closed`; default `active`. |
| `summary` | `str` | Yes | Summary of supported work in the episode, if supplied. |
| `decisions` | `list` / JSON | No | Work decisions, not classifier decisions; default empty list. |
| `unfinished_work` | `list` / JSON | No | Supported pending work; default empty list. |

Checks restrict status values and prevent an end before the start. The unique pair `(id, context_id)` is the target of source membership consistency constraints.

The old `resources` JSON column has been removed from the active schema. Source records provide the memberships. Previously stored resources JSON remains in nonempty `legacy_segments` archives.

The intended classifier selects a context per observation, while application code will determine segment membership. The previous classifier has been restored and does not yet use this schema. Summaries, work-decision extraction, task extraction, and automatic episode lifecycle management are not implemented.

## 13. Shared assignment fields

These columns are defined once in the SQLAlchemy `AssignmentFields` mixin and copied into **`desktop_activities`, `file_events`, and `browser_captures`**. The mixin is not another table.

| Attribute | Type | Nullable? | Purpose |
|---|---|---|---|
| `context_id` | `int` | Yes | FK: semantic context decision, independent of episode membership. |
| `segment_id` | `int` | Yes | FK: working episode. Must belong to `context_id` when supplied. |
| `assignment_status` | `str` | No | `pending`, `processing`, `assigned`, `unassigned`, or `error`. |
| `assignment_reason` | `str` | Yes | Why no assignment was accepted: `no_candidates`, `below_threshold`, `ambiguous`, `user_unassigned`, or migrated `legacy_unassigned`. |
| `assignment_scores` | `list` / JSON | No | Candidate IDs, names/descriptions, and scores; default empty list. |
| `assignment_method` | `str` | Yes | `classifier`, `rule`, or `user`. `rule` is supported by the schema; no automatic project-to-context rule is assumed. |
| `assigned_at` | `datetime` | Yes | Decision/correction timestamp. |
| `assignment_error` | `str` | Yes | Processing failure details. |
| `assignment_model` | `str` | Yes | Model/version identifier for future assignment writers; fingerprint population is not implemented in the restored classifier. |
| `assignment_revision` | `int` | No | Optimistic revision, incremented when work is claimed, retried, or manually corrected. |

The default status is `pending`. These fields support later source-specific classifier integration, including reason tracking, manual decisions, and retry recovery. That integration is **not retained** in this database-only change.

The intended automatic writer must preserve user assignments, compare revisions atomically, keep diagnostics out of model input, and distinguish low/ambiguous scores from proven absence of a context. Adding columns alone does not implement those behaviors.

Database checks require a context for status `assigned`, no context for status `unassigned`, a nonnegative revision, and matching context/segment references. A segment can be deleted without deleting the observation or its independent context assignment.

## 14. `desktop_activities`: AT-SPI/macOS accessibility observations

This replaces the generic `activities` table. Browser captures, file changes, and playback are not inserted here.

| Attribute | Type | Nullable? | Purpose |
|---|---|---|---|
| `id` | `int` | No | PK of the persisted desktop observation. |
| `capture_id` | `str` | No | Unique incoming observation UUID. Retained for deduplication and compatibility with the common observation pipeline; different from the SQLite PK. |
| `platform` | `str` | No | `linux` or `macos` for new collector records; `unknown` is retained for older data without reliable platform information. |
| `application` | `str` | Yes | Exposed application name. |
| `window_title` | `str` | Yes | Explicit, indexed top-level window title. Not the focused widget's accessible name. |
| `file_id` | `int` | Yes | Indexed FK to a matching tracked file; clears on file deletion. |
| `type` | `str` | No | Observed event type or `focus_span`. |
| `started_at` | `datetime` | No | Event occurrence time or interval start. |
| `ended_at` | `datetime` | Yes | End of an interval; null for point observations. |
| `data` | `dict` / JSON | No | Original common observation record and source-specific payload. |

Assignment fields from Section 13 are also present. A check rejects ends before starts.

The payload preserves accessible name, role, available document path, low-level details, and interval-ending reason. A real document path is matched against tracked file paths to obtain `file_id`; filenames in window titles are not guessed into links. Untracked/unavailable documents keep a null FK. Renames preserving file identity retain the association, while the originally observed path stays in history.

The desktop collector has been restored to its pre-change version. New platform-specific collectors, focus-interval generation, hover collection, and window-title/path enrichment are not included in this database-only revision.

The existing in-memory `backend.activity.model.Activity` is unchanged. It is not the new `DesktopActivity` ORM class and still needs a future intake adapter.

## 15. `file_events`: file-change observations

| Attribute | Type | Nullable? | Purpose |
|---|---|---|---|
| `id` | `int` | No | PK. |
| `capture_id` | `str` | No | Unique observation identity. |
| `file_id` | `int` | Yes | Indexed FK to the current file; clears on deletion. |
| `type` | `str` | No | Observed change kind, e.g. created/modified/moved/deleted. |
| `occurred_at` | `datetime` | No | Event occurrence time. |
| `path` | `str` | No | Source/event path retained in history. |
| `old_path` | `str` | Yes | Previous path when supplied for a move. |
| `data` | `dict` / JSON | No | Observation envelope and pipeline result: status, file identity, warnings, errors, etc. |

Assignment fields from Section 13 are also present. The watcher and file pipeline are restored unchanged. Routing their notifications to this new table requires a later integration change.

A file can have observations in several contexts/segments. A matching project is not blindly treated as a single semantic context. A future segment-resource query can include files linked from desktop observations even when those files were read without modification.

This table does not store file content snapshots. A deleted file's history remains, but its contents are not recoverable from its path alone.

## 16. `media_spans`: completed playback intervals

| Attribute | Type | Nullable? | Purpose |
|---|---|---|---|
| `id` | `int` | No | PK. |
| `segment_id` | `int` | Yes | Optional FK to an episode; cleared if that segment is deleted. |
| `platform` | `str` | No | Collector OS. |
| `application` | `str` | No | Player identity/display name. |
| `title` | `str` | Yes | Track title. |
| `artist` | `str` | Yes | Artist display value; multiple MPRIS artists are joined. |
| `started_at` | `datetime` | No | Playback interval start. |
| `ended_at` | `datetime` | No | Completed interval end. |
| `data` | `dict` / JSON | No | Player ID, album, track ID, ending reason, and other supplied metadata. |

An end-not-before-start check is enforced. Duration is derived from timestamps. This table does not carry classifier state and is not automatically assigned to the current context merely because music is playing.

Only the media storage table is retained. The macOS and Linux playback collectors added in the broader implementation were removed. No new media collection command is installed by this database-only revision.

## 17. Foreign-key relationships

| Child reference | Parent | Parents per child | Children per parent |
|---|---|---|---|
| `files.project_id` | `projects.id` | 0 or 1 | 0 or many |
| `chunks.file_id` | `files.id` | 1 | 0 or many |
| `virtualfolderfiles.folder_id` | `virtualfolders.id` | 1 | 0 or many |
| `virtualfolderfiles.file_id` | `files.id` | 1 | 0 or many |
| `links.source_id` | `files.id` | 1 | 0 or many outgoing links |
| `links.target_id` | `files.id` | 1 | 0 or many incoming links |
| `contexts.project_id` | `projects.id` | 0 or 1 | 0 or many |
| `segments.context_id` | `contexts.id` | 1 | 0 or many |
| Each classified source's `context_id` | `contexts.id` | 0 or 1 | 0 or many |
| Each classified source's `segment_id` | `segments.id` | 0 or 1 | 0 or many |
| Each classified source's `(segment_id, context_id)` | `segments.(id, context_id)` | Optional consistent pair | 0 or many |
| `desktop_activities.file_id` | `files.id` | 0 or 1 | 0 or many desktop observations |
| `file_events.file_id` | `files.id` | 0 or 1 | 0 or many file events |
| `browser_captures.resource_id` | `browser_resources.id` | 1 | 0 or many captures |
| `media_spans.segment_id` | `segments.id` | 0 or 1 | 0 or many intervals |

The three classified sources are desktop, file, and browser captures. Canonical files/resources have no permanent segment membership. Concrete source rows provide repeat occurrences across episodes.

The new source file FKs use `ON DELETE SET NULL`. The restored file pipeline still references the old ORM API and needs adaptation before it can run against this schema. Context deletion is restricted while referenced; removing a segment retains source records and their context decisions. Automatic domain deletion/retention workflows are not implemented.

## 18. Migration, usage, and remaining work

`database/migrations.py` performs a SQLite `BEGIN IMMEDIATE` transaction. It supports the current generic activity history and recep's file/focus/media history, preserves IDs needed by existing references, converts offset timestamps to UTC, and records a revision marker. Repeated initialization does not duplicate records.

Nonempty original tables are kept as `legacy_*` archives, including original browser payloads, arbitrary segment-resource JSON, and historical IDs. Archives are detached from live FKs so an old history record cannot prevent deleting a live file. Empty archives are removed. Migration failure rolls back the schema/data transition.

The independent diagram source in `database/test/main.py` matches the database models and writes `/tmp/core-database-schema.svg` by default. It does not initialize the real database.

No new classifier, collector, server RPC, evidence-query service, requirements, or application tests are retained. The previous versions of those files are restored. The application has not been integrated with the renamed tables/classes yet.

Other future work remains unchanged: automatic context creation, automatic segment lifecycle, summaries, reminders, notes/settings storage, semantic linking, and Tauri UI integration.
