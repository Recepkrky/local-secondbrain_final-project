> Historical snapshot at 1ccd7bf. For the current goal review, notifications and link controls see the [server guide](../backend/server/README.md). The projects table has since been removed.

**Core’s database and processing flow, inspected 21 December 2026**

This document describes the implementation currently in the working tree on hakan, including the integration of Recep’s branch at 43e3d31 and the local changes that preserve content keyword extraction, Linux collection, and boolean file-link validation. The working tree contains uncommitted changes. This is an implementation inspection, not a statement that every screen has been tested in the running desktop application.

The important distinction is between collection, segmentation, context assignment, and generative inference. They are separate activities with different schedules and resource costs.

| Work | Current trigger | Uses the generative LLM? |
|---|---|---|
| Desktop and browser collection | Collector activity | No |
| File parsing, OCR, embedding, indexing | File discovery or content changes | No, although OCR and BGE are models |
| Activity segmentation | Startup, batch trigger, or session-close housekeeping | No |
| Segment-to-context assignment | Hourly or manual classification | Deterministic assignment first |
| Selected context-decision review | The hourly/manual job | Yes, when questions exist |
| File relationship validation | Successful indexing or a content change | Yes, independently per candidate pair |
| Email reminder extraction | Eligible browser captures and startup recovery | Yes |
| Calendar, course and video suggestions | Relevant captures or scheduled checks | Rules rather than LLM inference |
| Proactive assistance | Two-hour opportunities or explicit user requests | Can use several bounded LLM calls |

The primary implementation references are [database models](../backend/database/main.py), [migrations](../backend/database/migrations.py), [context processing](../backend/context/pipeline.py), [queue and schedules](../backend/server/jobs.py), [reminders](../backend/server/reminders.py), and [proactive assistance](../backend/insights/plan.py).

---

**The live database and the latest implemented schema are currently different.**

The application database defaults to my_database.db at the repository root. The backend can use another path through its database command-line argument.

At inspection, that on-disk database still recorded only the source_history_v2, context_flow_v3, and file_links_and_review_v4 revisions. It had not received the migrations imported in the latest integration. In particular, it did not yet contain the reminder, insight, summary, stored-chunk-text, or full-text-search tables.

This matters when describing what exists. The latest code implements those features and initializes their schema on normal backend startup. Their implementation does not mean those tables already exist in a database that has not been reopened with the new code.

After the requested cleanup, the retired evidence, descriptions, and recaps tables and old recaps preference were removed from the live database. All other table rows were verified unchanged. A checked SQLite backup was saved alongside the database before cleanup. The unrelated newer feature migrations have not been applied to the live database during this cleanup. Both diagrams have been regenerated.

| Diagram | What it represents |
|---|---|
| [Current database](../backend/database/test/current_database.svg) | Read-only reflection of the actual database, with 14 non-internal tables after cleanup |
| [Implemented database](../backend/database/test/implemented_database.svg) | A fresh in-memory database initialized by current migrations, with 29 non-internal tables |

SQLite’s own bookkeeping tables, such as sqlite_sequence, are omitted by SQLAlchemy reflection. The implemented count includes FTS virtual tables and their shadow tables. These counts are not counts of user-facing features.

The [diagram program](../backend/database/test/main.py) no longer maintains or simplifies a separate schema. It reflects the live database by default. It also no longer removes the segment/context relationship or rewrites relationship cardinalities.

To regenerate the exact live-schema diagram from the repository root, run the following command.

~~~bash
backend/.venv/bin/python -m backend.database.test.main   --output backend/database/test/current_database.svg
~~~

To preview the schema produced by all current migrations without changing the live database, use implemented mode.

~~~bash
backend/.venv/bin/python -m backend.database.test.main   --schema implemented   --output backend/database/test/implemented_database.svg
~~~

The database argument can point to a different SQLite file. Output can be SVG, PNG, PDF, or DOT.

~~~bash
backend/.venv/bin/python -m backend.database.test.main   --database /path/to/core.db   --output /tmp/core-schema.dot
~~~

Live mode opens SQLite with mode=ro. Implemented mode creates only an in-memory database. Neither mode copies user records into the diagram. Tests verify that reflection leaves database bytes unchanged, includes migration-only tables, and preserves the ORM’s declared columns and foreign keys in implemented mode.

---

**The database separates original sources, semantic organization, generated outputs, and operational state.**

There are 17 ORM tables in the current code.

| Table | Responsibility and important connections |
|---|---|
| projects | Physical project roots. A project is a resource grouping and is not inherently a user goal. |
| files | Physical path, content hash, indexing status, and optional project_id. |
| chunks | Chunk metadata belonging to a file. Stores page, heading, section index and character offsets. |
| links | File-to-file relationships. source_id and target_id reference files. Stores decision, version hashes and selected chunk IDs. |
| link_requests | Durable pending linking work, keyed by file_id and its requested content hash. |
| browser_resources | Browser resource identity and the latest resource metadata/payload. |
| browser_captures | Individual deliveries or occurrences belonging to a browser resource. Keeps the original capture payload and payload hash. |
| desktop_activities | Desktop observations, window title, application, timing and payload. Can reference a physical file and a segment/context. |
| file_events | Indexing, rename and deletion history. These remain stored even though automatic file events no longer form semantic segments. |
| media_spans | Playback occurrences. Can be associated with an overlapping segment. |
| segments | Activity threads, time range, centroid, resource anchor, assignment decisions, status and optional context_id. |
| contexts | Longer-running projects or interests. Includes name, status, optional project_id and working summary. |
| runtime_state | JSON values for persistent scheduler deadlines, keyword caches/statistics, processing markers, preferences for some backend features, and other operational state. |
| reminders | Actual manual or accepted reminders, including due time, recurrence, status and provenance. |
| reminder_suggestions | Proposed reminders awaiting a user decision. An accepted suggestion can reference its created reminder. |
| summaries | Generated segment/context memory summaries, input fingerprints and source references. |
| insights | Proactive For you cards, citations, feedback, approval state and optional saved-note ID. |

Important relationships follow this general structure.

~~~mermaid
flowchart LR
  Projects --> Files
  Files --> Chunks
  Files --> Links
  Files --> LinkRequests
  BrowserResources --> BrowserCaptures
  Contexts --> Segments
  Segments --> DesktopActivities
  Segments --> BrowserCaptures
  Segments --> MediaSpans
  Contexts --> Insights
  ReminderSuggestions --> Reminders
~~~

The arrows describe ownership or reference direction conceptually. Use the ER diagrams for declared foreign-key connections. Inspect the reflected metadata or model definitions for full nullability, index and CHECK-constraint details, which an ER picture does not completely express.

Several references are logical references rather than enforced SQL foreign keys.

- summaries uses scope plus ref_id to identify either a segment or a context.
- Source references and citation lists inside JSON payloads name tables and IDs.
- links.source_chunk and links.target_chunk are integer references checked by application code.
- chunk_texts.chunk_id is matched to chunks.id by application code. Its migration-created table does not declare that foreign key.
- insights.note_id identifies a physical note filename rather than a separate notes table.

An activity row stores both segment_id and context_id. The context is also available through its segment. This duplication is intentional in the current implementation, and pipeline operations and user edits must keep the values synchronized.

A segment may have no context. That represents an unassigned result. Context states are provisional, active and archived. Segment states include active, suspended and closed, although the adopted flow primarily rebuilds active sessions and closes completed ones.

The retired evidence, descriptions, and recaps models and tables have been removed. Source rows and segment centroids remain authoritative. Keyword extraction keeps its own bounded cache in runtime_state, while the context job also has an in-memory embedding cache. The retired standalone ModernBERT worker, old collector entry point, backup source file, unreachable GeneratedFilesPage, recap RPCs, and old recap settings controls have also been removed. File linking and For you assistance remain active.

Startup performs an idempotent check for those three retired tables, backs up a database containing them, and drops them in dependency order. Existing migration history remains available for fresh installation and upgrades. This cleanup adds no schema-version revision.

Additional tables come from migrations rather than ORM classes.

| Table group | Purpose |
|---|---|
| core_schema_version | Records which migrations have completed. |
| chunk_texts | Stores extracted text by chunk ID. |
| chunk_words | FTS5 word index used by keyword retrieval. |
| chunk_trigrams | FTS5 trigram index used for additional lexical matches. |
| FTS shadow tables | SQLite’s internal storage for those FTS indexes. Application code should not edit them directly. |

The full-text indexes require a sufficiently recent SQLite build. Stored chunk text remains useful independently of whether FTS is available.

Several important things live outside this database.

| Location | Contents |
|---|---|
| Original watched paths | Physical user files, including managed notes. |
| backend/embedding/indexes/ | FAISS indexes and their file/chunk/version mapping. |
| backend/models/ | BGE and the installed GGUF model. |
| ~/.config/core/settings.json by default | General preferences and model selection. XDG_CONFIG_HOME can change the base directory. |
| The selected notes directory | Managed .note.md and .note.txt files. |
| React state | Current chat messages. There is still no persisted conversation/message schema. |

Not every backend feature preference has moved into settings.json. Reminder-source switches and For you switches currently use runtime_state. Theme, profile and prompt-related frontend preferences retain existing browser storage.

---

**Recep’s commit history explains the combined pipeline, but it does not establish that immediate context assignment is universally better.**

The premise needs a distinction. Recep’s current branch is not running an LLM on every activity. It performs deterministic segment/context processing together, with selected LLM review hourly or manually.

There are useful records in the history.

| Reference | What it says |
|---|---|
| 050536d | Introduces a combined context pipeline that reads new rows and open-session rows, rebuilds the open session, and decides contexts in the same run. It originally ran at startup, every five minutes and on request. The author reports approximately 0.5 seconds on five days of history. |
| 6b9d09a | Keeps Recep’s session-based flow after comparing it with an older Hakan implementation on six labeled scenarios and a history copy. It reports segment/context F-scores around 0.87/0.89 versus 0.69–0.70, fewer segments, and an hourly LLM check improving the reported context score. |
| 298c110 | Explicitly says that every switch, capture and file result had been waking a run that rebuilt the open session. It adopts our batching trigger of 32 notifications or 20 seconds after the first. Five-minute passes remain for session-close housekeeping. |
| main_plan.md at 6b9d09a, section 6 | Contains the reported comparison and threshold rationale. Later roadmap text can differ, so inspect that revision when checking the historical claim. |
| backend/context/flow.py | Documents the 45-minute session gap, stricter short-group threshold and trusted context-prototype rules. |

These are author-reported measurements of earlier implementations. They are not a fresh evaluation of the current integration, current content-enriched embeddings, or every user’s workload.

The explicit reason for batching is avoiding repeated open-session rebuilding on every event. The combined context decision appears to have been kept as part of a cheap deterministic pipeline. I did not find a statement proving that assigning contexts on every batch is better than waiting an hour.

Our integrated version follows your chosen timing. It uses Recep’s segmentation/context rules while enabling context assignment only for hourly/manual jobs. Ordinary batches and five-minute housekeeping do not classify contexts. The five-minute timer is therefore not an extra automatic context-classification schedule.

---

**Activities become segments through BGE embeddings and session-level grouping.**

The current path is implemented in backend/context/items.py, keywords.py, flow.py, pipeline.py and job.py.

~~~mermaid
flowchart TD
  Collect[Collectors durably save original observations] --> Batch[Batch trigger]
  Batch --> Load[Load pending rows and open-session evidence]
  Load --> Clean[Clean processing copies and consolidate browser/window duplicates]
  Clean --> Keywords[Extract or reuse content keywords]
  Keywords --> BGE[BGE embeddings]
  BGE --> Sessions[Build working sessions]
  Sessions --> Threads[Group related activities within each session]
  Threads --> Save[Save segments and source-row assignments]
  Save --> Later[Hourly or manual context assignment]
~~~

Collection continues while processing runs. Source rows are committed independently, and the pending-notification counter is reset before a run so later notifications belong to the next opportunity.

The adopted implementation uses batch triggers rather than a strict two-list buffer. It reads pending source rows and may rebuild all rows of an open session. Therefore, reaching 32 notifications does not guarantee that exactly 32 activities are processed. There is no hard bound of 32 on the amount of open-session history revisited in a run.

Processing copies normalize titles. The originals remain in source tables. Recep’s rules filter idle spans, Core’s own window, listed system/player windows, title-only noise, and desktop spans shorter than five seconds. Browser captures can replace matching window descriptions and share source references to avoid double counting.

Those filtering rules are broader than the earlier Hakan implementation. They can exclude a short desktop action even when it matters. A separate browser capture may preserve the action, but it is not guaranteed. Generic titles can also be filtered before content keyword enrichment has an opportunity to help them.

File events remain in the database but are excluded from segmentation. Indexing a file is not treated as a user activity by this flow. Media metadata can attach to an overlapping segment rather than creating an independent semantic thread.

Content keyword extraction then enriches surviving activity descriptions.

- It reads available fields such as body, content, abstract and transcript.
- It preprocesses and removes stop words before term counting.
- It uses bounded, approximate smoothed TF-IDF statistics.
- It appends up to 16 terms to the activity title.
- It caches results by content hash, with a 512-entry cache, a 12,000-term vocabulary cap and periodic count decay.

This stage does not create contexts itself. It improves the text supplied to BGE. It only uses content the source already captured. The Linux collector still collects focused-window metadata rather than arbitrary document text through AT-SPI.

The old ModernBERT implementation and standalone classification worker have been removed. The BGE model is bge-small-en-v1.5. Its current ONNX configuration uses CPUExecutionProvider. Generative-model GPU settings do not automatically move BGE to the GPU.

The adopted segment rules differ from our earlier five-candidate formula.

| Rule | Current value or behavior |
|---|---|
| Session boundary | A gap of 45 minutes closes a session. |
| Ordinary thread grouping | Average-linkage similarity threshold of 0.60. |
| Short-group handling | Groups seen for under 60 seconds require 0.70 unless the continuity rule links them. |
| Same-site continuity | Up to 0.10 similarity bonus for nearby activity, using a 180-second window. |
| Resource anchors | Shared project-folder, repository, document or playlist anchors can merge groups into one thread inside a session. |
| Weak terminal descriptions | Can join the dominant project thread or nearby busy work through heuristics. This is an internal weak flag, not a separate supporting-evidence category. |
| Browser point events | Receive a heuristic 30-second weight. This is not measured viewing duration. |
| Segment representation | A time-weighted centroid, representative title and dominant resource anchor. |
| Open sessions | Rebuilt as evidence arrives, with existing IDs reused where source-row overlap supports reuse. |

The previous centroid/best-individual/time-decay formula is no longer the active segment-assignment algorithm.

A return to earlier work inside the session can join the same thread. Returning after the session gap normally produces a new segment that may later share a context.

Brief activity and context visibility are also different things. Some short actions remain in source records and segments, while unassigned segments under two minutes are hidden from the current unassigned-context list. Absence from that card does not prove the original capture was deleted.

---

**Segments become contexts on hourly or manual jobs.**

The context job calls the pipeline with context assignment disabled for ordinary background batches. An hourly or manual job enables it and then runs selected LLM review.

The decision order follows Recep’s rules.

1. If a segment’s main resource anchor matches a context anchor, use that context. Where multiple contexts share the anchor, choose the nearest representation.
2. A segment with an anchor is excluded from similarity candidates that already have a different anchor.
3. Otherwise require centroid cosine similarity of at least 0.70 and a lead of at least 0.03 over the runner-up.
4. A sufficiently long segment, normally at least 600 active seconds, can open a provisional context.
5. Other segments remain unassigned. Similar unassigned segments can collectively open a context when the grouping and duration rules are satisfied.

Only rule, new and user assignments shape the trusted context representation. Similarity-only members do not immediately pull the prototype toward themselves. The representation is time-weighted.

This prevents one uncertain similarity match from reinforcing itself. However, a wrong anchor rule can still become trusted. Resource identity and shared purpose remain different concepts, even though the adopted rules give anchors strong authority.

The main anchor needs at least 40% of the topical activity time. This is a heuristic rather than proof of a goal.

Open segments wait for closure during scheduled/manual context assignment. Manual classification also excludes the most recently active segment, including a recently closed latest segment. These protections reduce premature assignment while the user may continue that work.

The LLM reviews selected context decisions after deterministic assignment.

| Review rule | Current behavior |
|---|---|
| Eligible segments | Closed segments with at least 30 active seconds. |
| Uncertain similarity assignment | Considered when similarity is below 0.85. |
| Unassigned segment | Considered when a context reaches at least 0.50 similarity. |
| Per-run limit | Up to six questions. |
| Offered choices | Up to three contexts. |
| Evidence | Compact segment/context examples, including representative titles. |
| Allowed outcome | Confirm, remove, or move under the reviewer’s validation rules. |
| Move restriction | A different context must be the embedding-ranked first choice. |
| User/rule/new assignments | Not automatically reconsidered by this reviewer. |
| Results | Recorded in segment decisions. Unclear/error outcomes can suppress repeated questioning. |

This is context-level review. The separate Hakan activity-level LLM correction module was removed when adopting Recep’s flow. An earlier explanation about two separate activity/context review stages no longer describes the current code. Other LLM calls still exist for linking, reminders, summaries and assistance.

There are still limitations. Thresholds have not been recalibrated for our keyword-enriched inputs. Same-anchor rules can merge different goals. Similar technologies in different projects may be separated even when their purposes align. Those are known trade-offs in the adopted implementation.

---

**The priority queue chooses the next job; it does not interrupt a running inference.**

The queue lives in backend/server/jobs.py. One inference worker executes one job at a time in each Python backend process.

| Priority | Work |
|---|---|
| USER, 0 | Explicit chat, explicit tool requests, manual classification and other explicitly queued generation. |
| REVIEW, 1 | Scheduled context assignment/review. |
| LINK, 2 | Automatic file linking and queued email-reminder extraction. |
| ASSIST, 3 | Automatic assistance. |

Explicit operations routed through the user handlers receive user priority regardless of their normal background category. Simple CRUD requests can run through RPC workers without waiting for inference because they do not need the generative model.

Jobs carry an ID, a deduplication key, progress text, state, a completion Future, a cancellation Event and optional dependencies. Active jobs with the same key are deduplicated. A higher-priority duplicate can promote a waiting job. Dependency priority can be promoted along with user work.

The queue ages waiting jobs by one priority level per minute to protect them from starvation. After selecting an aged job, the next selection disables that boost once, allowing user work to win again. This means priority is not an absolute promise that every new user request jumps ahead of every old background job.

Consider your example.

~~~mermaid
sequenceDiagram
  participant L as Running link job
  participant Q as Shared queue
  participant U as User
  U->>Q: Chat request arrives
  Note over L: Current job continues
  L->>L: Finish its remaining pair validations
  L->>Q: Job completes
  Q->>U: Normally run queued chat next
  Note over Q: Then review/link work, subject to aging and budgets
~~~

If file linking already started, the worker finishes that job’s current scheduling group. A link job can contain up to four separate pair validations. A context-review job can contain several model calls. Arrival of a chat request does not make either job yield between those calls.

Queued work has not started, so there is nothing to freeze or resume. It remains in memory until selected. A running job retains its Python execution state and runs to completion unless it encounters a cancellation check or an error.

Explicit cancellation sets an Event. Job.check raises CancelledError when the code next checks it. That is cooperative cancellation.

- A llama-cpp-python generation is not interrupted token by token by this mechanism.
- An Ollama HTTP request is not immediately aborted by this Event.
- The current request may finish before its result is discarded at the next check.
- Cancellation does not resume the job later from the same model token.
- A new job must be submitted to perform the work again.
- Already committed work can remain. For example, validated file pairs committed before cancellation remain saved.

Some work survives restart independently of the in-memory queue.

| Work | Restart behavior |
|---|---|
| Accepted source observations | Already durable in SQLite. |
| Pending file linking | link_requests can be recovered. Same-version failures/cancellations are suppressed in memory until restart. |
| Hourly/two-hour schedules | Deadline values persist in runtime_state. Missed offline opportunities are skipped/coalesced rather than replayed one by one. |
| Ordinary queued chat | Not persisted as a resumable job. |
| Reminder source processing | Uses persistent processing markers and dedupe keys. |
| Queue history | Only the most recent 40 job records in memory. |

The scheduler advances its due time before submitting the job. A failed hourly job therefore does not automatically get an immediate retry. The next fixed opportunity or a manual request is needed.

The queue is shared within one backend process. It is not a system-wide GPU/CPU scheduler across multiple Core processes, manual Python scripts and other Ollama clients.

BGE embedding, file watching, OCR, parsing, batch segmentation, database operations and some rule-only reminder checks run outside the inference queue. They can consume CPU or hold a lock while chat is waiting. The generative-model lock protects one model instance in one process, not all computation on the computer.

**The queue has useful protections, but it is not bug-free.**

The following distinctions separate confirmed behavior from risks that still need engineering work.

| Finding | Meaning |
|---|---|
| Running jobs are non-preemptive | Expected design. Chat can wait behind all calls inside an already-running background job. |
| Cancellation latency is unbounded by token checks | Real limitation. The model call must return, fail or time out before normal cooperative checks run. |
| Closing the queue joins the worker without a timeout | A stalled model can stall Python shutdown. Rust has its own backend shutdown grace period and can eventually terminate the child. |
| Budgets are advisory estimates | No OS-level RAM, GPU-memory or CPU enforcement is implemented. |
| Ollama resource accounting is incomplete | Estimates still mainly describe the built-in GGUF model, its context cache and the Python process. Ollama’s model allocations are not accurately modeled. |
| Indexing and OCR run outside this queue | User priority cannot stop those tasks from competing for CPU, memory or disk. |
| Background job count is not bounded by the RPC pending limit | A large indexing backlog can create many queued jobs. |
| Failures can suppress work until restart | File-linking attempt markers are in memory; email extraction also records errors persistently to avoid repeated expensive failures. |
| Dependencies have no explicit cycle detection | An incorrectly constructed internal dependency graph can leave jobs waiting forever. |
| Manual review can join a running hourly review | Both use the review deduplication key. A running automatic job is promoted but its function is not replaced, so the manual latest-segment exclusion is not guaranteed in this overlap. |
| Internal Future cancellation is unsafe | A concrete failure path exists if internal code directly calls Future.cancel instead of Queue.cancel. |
| Callbacks execute during job completion | Slow response handling or callbacks can delay the worker and queue lock. This is a risk, not a measured failure in normal use. |

I reproduced two internal Future edge cases without running application work. Completing a directly cancelled Future makes _finish raise InvalidStateError. A dependent job whose dependency Future was directly cancelled makes _choose raise CancelledError. Those exceptions can escape the worker’s normal job-error handling. The public jobs.cancel route uses the Event path and does not directly cancel the Future, so ordinary UI cancellation does not take this path.

A robust improvement would use safe Future completion, protect scheduler selection from dependency errors, detect dependency cycles, and make cancellation checks available inside supported model calls. Smaller inference jobs would reduce chat latency even before adding token-level cancellation.

I also reproduced the duplicate-key behavior with a running automatic review and a manual submission. Both submissions returned the same job, and its result came from the automatic function. That confirms the mechanism behind the manual/hourly overlap risk, although I did not trigger it in the desktop UI.

This documentation task does not fix those queue issues. Passing the existing tests does not establish latency, memory safety or correctness under every cancellation/restart race.

---

**Reminders are now backend-backed, with separate suggestions and actual reminders.**

This is the Recep reminder implementation you explicitly approved during integration. It replaces the earlier UI-only status.

Manual reminders support creation, editing, completion and deletion. The backend validates fields and converts local input into UTC storage. The current recurrence choices are once, daily and weekly. Undated reminders can be stored, but they do not emit a due event until a due time is set.

A suggested reminder is not an active reminder. The user accepts or dismisses it. Acceptance creates a reminders row, links the suggestion to it and preserves source information.

| Source | Current behavior |
|---|---|
| Gmail and Outlook | Eligible captured email content can be sent to the LLM to extract suggestions. |
| YouTube Watch later | Rule-based suggestions for an unwatched saved-video backlog. |
| Partly watched YouTube videos | Rule-based continue-watching suggestions after an absence. |
| Google Calendar | Structured capture data becomes suggestions after date/status validation. |
| Moodle | Captured course activity and deadline data becomes suggestions. |
| Manual input | Creates an actual reminder directly. |
| Legacy frontend reminders | Can be imported into backend storage. |

Email extraction is queued at LINK priority. It uses the captured subject, sender, reference date/time and up to 2,500 body characters. It asks for at most three items and validates quoted support, parsed dates and time bounds before storing suggestions.

The backend skips verification-code emails and repeated messages it has already processed. Startup recovery considers eligible email captures from the preceding 14 days. Processing outcomes are recorded, including errors, so invalid extractions do not run on every tick.

Video suggestions do not need the LLM. The code scans a 30-day capture window, considers Watch later saves/removals and viewing history, and looks for partly watched videos around 20–80% completion after at least two days without returning. The saved-video backlog threshold is three unwatched saves. Suggestions use dedupe keys and do not automatically create active reminders.

Calendar captures use bounded horizons. Opened events have a 30-day horizon, while bulk day/week/month views generally suggest only the coming seven days. Declined or unsuitable events are filtered. Moodle uses a 120-day course horizon and tracks submitted/completed activities where the adapter supplies that evidence.

These integrations depend on the extension actually capturing the relevant page. They are not permanent background synchronization with Gmail, Calendar or Moodle APIs. A changed event that the user never revisits might not be observed.

The recording backend checks due reminders about every 30 seconds. All-day reminders are announced at 09:00 local time. notified_at prevents repeated announcements of the same occurrence. Completing a recurring reminder advances it to its next occurrence and clears the notification marker.

Startup identifies reminders that became due while Core was closed. The UI also asks for overdue reminders after connecting so it can recover alerts that were emitted before the frontend listener was ready.

The current UI displays reminder banners and supports actions such as completion and snoozing. This is not a system service that wakes a shut-down computer or guarantees an operating-system notification while Core is closed. The general desktop-alerts preference should not be interpreted as proof of a complete native notification implementation.

Source references are preserved as JSON and quotes. They are provenance, not proof that an LLM correctly interpreted a commitment. Suggestions need user review, especially with ambiguous dates, forwarded messages, time zones and changed deadlines.

---

**AI assistance starts as stored cards and becomes a physical file only when saved.**

The active package is backend/insights. Its flow combines memory, deterministic opportunity signals, an LLM planner, bounded tool execution, an LLM writer, and validation.

Automatic opportunities occur every two hours through the shared scheduler. Batch context updates do not independently queue automatic assistance. Explicit refresh requests can run sooner at user priority.

At an opportunity, the system checks whether assistance is enabled, whether there is meaningful evidence, resource headroom, duplicate suppression, cooldowns and previous user feedback. An opportunity can finish without generating anything.

The memory layer can summarize closed segments. Segments under five active minutes get a deterministic summary from representative titles. Longer eligible segments may get a model summary. The implementation caps model summaries at 12 per hour and limits context summaries to the newest eight segment summaries, with additional age/new-evidence checks.

Those checks are computation gates inside an assistance opportunity. They do not create a new ten-minute automatic schedule in the integrated version.

The planner examines signals such as returning to a context after days away, sustained work that could benefit from synthesis, or a potentially relevant older resource. It can choose to skip.

Automatic planning also has limits such as four planner attempts per hour, three cards per hour, ten per day, and cooldown/retry gates. Manual operations can have different gates. These constants control work inside opportunities and do not add automatic schedules.

If it proceeds, Python permits at most two bounded read-only tool actions. Supported actions include reading an offered source, searching local material, inspecting a timeline and requesting web research. Results are bounded, and the writer receives a compact dossier.

The writer returns a title and short cited body. Python checks source numbers and applies grounding checks. Each body sentence must cite valid sources, and lexical overlap checks attempt to reject clearly unrelated citations. These checks reduce errors but do not prove that every factual statement is entailed by its source. Some provenance fields still use a default model label, so they should not be assumed to identify the exact selected Ollama model.

Web research is not executed automatically. It produces a needs_approval card. Only explicit approval executes the configured search provider and revises the card using returned material.

The resulting card is stored in insights, with its context, body, source references, input fingerprint, status and feedback. Summary text is stored in summaries. Neither operation alone creates a physical file.

Saving a card as a note calls insights.save and then the normal note store.

~~~mermaid
flowchart LR
  Opportunity[Scheduled or manual opportunity] --> Evidence[Recent work and memory]
  Evidence --> Planner[Planner may skip]
  Planner --> Tools[Bounded allowed tools]
  Tools --> Writer[Cited card and validation]
  Writer --> SQLite[Insight stored in SQLite]
  SQLite --> User[User chooses Save as note]
  User --> Note[Physical .note.md file]
  Note --> Watcher[Normal indexing and file linking]
~~~

The default notes directory is ~/Documents/Core/Notes. CORE_NOTES_DIR can configure it. The integration also respects a notes directory previously pinned by this installation, so existing notes are not silently moved. The backend adds the notes directory to watched locations when needed.

The saved Markdown includes the card body and numbered source references. insight.note_id records the filename. Filename collisions and changes to existing files go through the note store’s validation rather than blindly overwriting another document.

Generated cards are currently For you outputs. A general autonomous artifact editor that continuously creates arbitrary files under every project directory is not implemented. The current save action is explicit.

Not useful dismisses a card and prevents regeneration for the rejected input or matching title/context under the deduplication rules. Not now dismisses without expressing the same permanent judgment. Context muting and feature controls can also suppress future suggestions.

The older recaps table, generator, API, unreachable page and preference controls have been removed. The scheduled opportunity queues For you.

There is still no persisted chat conversation table. Summaries, insights and reminder suggestions are not chat history.

---

**OCR text is cached per chunk in SQLite after the latest migrations and indexing run.**

Original documents remain on disk. Images and scanned PDF pages are parsed through the OCR path, using RapidOCR where needed. A PDF with usable embedded text can avoid OCR for that text.

Parsing produces an in-memory Document containing sections. Indexing splits section text into chunks, currently up to 384 BGE tokens with 64-token overlap.

Storage is divided across components.

| Place | What is stored |
|---|---|
| Original file | Original PDF, image or document. |
| chunks table | File association, page/heading and offsets locating the chunk in parsed sections. |
| chunk_texts table | The extracted text for each indexed chunk. |
| FTS tables | Search indexes over chunk text, where supported by SQLite. |
| FAISS indexes | Numeric vectors, not a readable OCR transcript. |
| Index manifest | Mapping among file versions, file IDs and chunk IDs. |

The key lookup is conceptually the following SQL.

~~~sql
SELECT c.file_id, c.chunk_index, c.page, t.text
FROM chunks AS c
JOIN chunk_texts AS t ON t.chunk_id = c.id
WHERE c.file_id = ?
ORDER BY c.chunk_index;
~~~

This query requires the latest migrations. It will fail against the inspected old live database because chunk_texts is not present there yet.

Newly indexed chunks write their text immediately. Startup backfill fills cached text for older unchanged indexed files. Retrieval and link validation first use cached text after verifying that the physical file still matches the indexed hash. If stored text is missing, code can still fall back to parsing/OCR.

That fallback explains the performance change in Recep’s commits f1c46db and 3120151. The author observed repeated parsing/OCR during search and linking, including a reported search taking approximately 10.5 minutes. The first commit cached chunk text, and the second ensured direct _read_chunk callers also used it. Those are historical observations, not a timing guarantee for this computer.

Core does not automatically write a separate complete OCR .txt file beside the original. Concatenating chunk_texts also duplicates overlap and does not perfectly reconstruct page layout. The cache is searchable extracted content, not an archival transcription of the original formatting.

Changed or deleted files invalidate their indexed version. Reindexing updates the chunk records, cached text and search indexes. Removing a file removes the associated cached chunk data through application cleanup.

---

**The main remaining risks are measurable, rather than reasons to assume everything is complete.**

The database visualization now follows the actual schema, but the live schema must still be initialized by the new backend before the new features can use their tables. The implemented diagram is a preview of that result.

The keyword extractor is approximate and bounded. The adopted clustering and anchor thresholds have not been re-evaluated on a comprehensive labeled set using the enriched descriptions.

The queue protects generative concurrency inside one process, but does not preempt inference or govern all OCR/BGE/indexing work. Cancellation, shutdown and resource accounting have the limitations described above.

Boolean file linking now considers every above-threshold candidate independently and can save multiple links. It still depends on candidate recall, a selected passage from each file, the retained 640-character truncation and the model’s true/false judgment. Negative pair decisions are cached by file versions, so changing only the selected model does not automatically reconsider those pairs.

Reminders and assistance preserve provenance and require review where appropriate. They can still misinterpret captured content, miss unseen source changes or produce unhelpful suggestions.

The schema-rendering tests added in this task passed. Earlier integration verification completed the backend suite, browser-extension tests, frontend build and Rust check. Those results do not replace visual testing or workload measurements in the running application.
