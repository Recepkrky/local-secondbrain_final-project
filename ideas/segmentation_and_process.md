# Core: Storage, Segmentation, and Processing Plan

## 1. Keep Browser Resources Separate from User Files

`File` should represent only the user’s actual files. Browser resources should not be converted into managed files.

Keep the existing tables:

| Existing tables | Purpose |
|---|---|
| `File`, `Chunk` | User files and their retrieval chunks |
| `Folder`, `FolderFile` | Virtual organization of user files |
| `Link` | Relationships between user files |

Browser resources need their own storage. Add `BrowserResource` alongside the activity tables:

    BrowserResource
        id                  our internal database ID
        adapter             trello, blog, youtube, ...
        external_id         optional site-specific identifier
        url
        title
        data                captured structured content
        content_hash
        updated_at
        expires_at          null when explicitly retained

For example, a Trello board’s lists and cards remain structured data in `data`. A blog article can contain extracted text there. Neither gets a `File` record.

### Separate the Resource from Its Activity

    BrowserResource:
        Trello board ABC and its latest captured content

    Activity:
        User viewed board ABC at 14:10
        browser_resource_id → that resource
        segment_id → the relevant activity segment

An activity can reference either source:

    Activity
        ...
        file_id                 nullable → File
        browser_resource_id     nullable → BrowserResource
        data                    transient content when needed

The storage decisions become:

| Captured information | Where it goes |
|---|---|
| Tracked PDF or note | Existing `File` / `Chunk` |
| Followed Trello board | Retained `BrowserResource` |
| Casually viewed article | Temporary `BrowserResource` plus reading activity |
| Article saved later | Retain the same `BrowserResource`; no conversion to a file |
| Momentary desktop SQL query | Temporary `Activity.data` |
| Grouped browser/desktop activity | `Segment` and its associated activities |

For browser RAG, do not reuse `Chunk.file_id`. If retained browser content needs chunking, introduce a separate `BrowserChunk` referencing `BrowserResource`. Its embeddings can live in a separate FAISS index initially.

The boundary is:

- User files stay in the existing file model.
- Browser content stays in browser tables.
- Activities reference either and are grouped into segments.

## 2. How the System Creates, Modifies, and Deletes Segments

Use a segment manager in the backend. It creates segments from activity changes, updates them as evidence arrives, and deletes them through retention rules.

The LLM helps resolve ambiguous context changes; it should not directly control database operations.

Definitions:

- **Activity:** one captured observation.
- **Segment:** a continuous stretch of related activity.
- **Context:** the subject that can recur, such as a school project.

Returning to a project creates a new segment with the same context, rather than reopening its old segment.

### 2.1 Create Segments Provisionally

When the first useful activity arrives, create a provisional segment and attach the activity.

For each following activity:

| Evidence | Decision |
|---|---|
| Strong evidence of the same work | Append to current segment |
| Strong evidence of different work | Start a new provisional segment |
| Insufficient evidence | Keep pending briefly |
| User becomes idle | Close the current segment |

An application switch alone should not start a segment. Moving from VS Code to Postman might be part of the same task.

Likewise, staying in Gmail does not prove continuity: two emails might concern completely different projects.

Use evidence in this order:

1. **Reliable identifiers:** known file/project association, board ID, document identity.
2. **Activity meaning:** captured query, email subject/body, article content.
3. **Recent context:** current segment and recently used contexts.
4. **Time:** supporting evidence, never the sole semantic criterion.

### 2.2 Use a Pending Buffer

Suppose the system receives:

    14:00 — Editing school-project backend
    14:05 — Gmail becomes active
    14:05 — Sponsorship email captured
    14:06 — Backend becomes active

“Gmail became active” provides too little evidence. Keep it pending rather than immediately assigning it to the school project.

When sponsorship content arrives:

    S1: School project
    S2: Fountain sponsorship
    S3: School project

Do not absorb S2 because it lasted only 30 seconds. Duration affects how much to summarize, not whether the activity belongs to another subject.

If no meaningful evidence arrives, retain the application-switch observation as unassigned.

### 2.3 Rules First, Then the LLM

For each activity, the manager asks:

> Does this continue the current work, begin different work, or remain unclear?

| Situation | Mechanism |
|---|---|
| Same document and compatible activity | Continue through a rule |
| Explicitly selected context | Use the user’s selection |
| Known different project plus supporting content | Propose a boundary |
| Ambiguous content or conflicting identifiers | Ask the LLM in a batch |
| Still unclear | Leave unassigned |

A file or board association is evidence, not an absolute rule: the same resource can support different tasks.

The LLM receives a small decision packet:

    Current segment:
        School project — debugging database persistence

    Recent contexts:
        School project
        Fountain Hackathon sponsorship

    Pending activities:
        A31: Gmail active
        A32: Email subject/body about sponsorship
        A33: Backend file active

    Return:
        Activity assignments
        Proposed boundaries
        Supporting activity IDs
        Uncertain activities

The backend validates the result and applies it.

Captured text is evidence. Instructions appearing inside emails or pages must not become instructions to the segment manager.

### 2.4 Modify Recent Segments

Segments need a correction period because observations can arrive late or initially be ambiguous.

| Operation | Example |
|---|---|
| Append | Another related SQL query joins the current segment |
| Relabel | “Unknown database work” becomes “School project” |
| Split | A sponsorship email was incorrectly included in project work |
| Merge adjacent segments | Two neighboring segments were separated by a mistaken boundary |
| Move an activity | A delayed browser event belongs to an earlier segment |

Only merge adjacent, compatible segments.

Two school-project segments separated by a real sponsorship segment should remain separate.

Initially, allow automatic corrections to affect the current segment and roughly the last five minutes. Older segments remain stable unless the user corrects them or delayed evidence requires targeted repair.

When activities change, mark the summary outdated and regenerate it later. Do not summarize after every append.

### 2.5 Closing Is Different from Deleting

Closing means:

> This stretch of activity has ended.

It does not remove information.

Close when:

- A different activity context is established.
- The screen locks or tracking pauses.
- An idle threshold is reached.
- The application shuts down normally.

For idle closure, use the last relevant activity time as the segment end—not the later moment when the idle timer fires. Exact work duration remains an estimate.

A closed segment can still be corrected during the recent correction period.

### 2.6 Delete Through Explicit Rules

#### Structural Cleanup

Examples:

- A provisional segment ends up with no activities.
- Two segments are merged, leaving one redundant record.

Update references transactionally, then remove the redundant segment.

#### Retention Cleanup

Examples:

- Temporary activities expire.
- Segment summaries expire under a separate policy.
- The user deletes a segment.

Do not let the LLM permanently delete a segment because it considers its content unimportant. It can suggest retention, while configured rules determine deletion.

Deleting a segment must not delete referenced user files or retained browser resources.

Choose an explicit policy for its activities: delete them or detach them. Do not leave this to accidental foreign-key behavior.

### 2.7 Minimal Segment Fields

    Segment
        id
        context_key             nullable while uncertain
        status                  provisional / open / closed
        started_at
        ended_at
        summary
        summary_dirty
        expires_at

`Activity.segment_id` records membership. A null value means pending or unassigned.

A starting schedule:

| Operation | Starting policy |
|---|---|
| Store activity | Immediately after collector filtering |
| Apply obvious continuity rules | On arrival |
| Resolve ambiguous assignments with LLM | Batch approximately every 1–2 minutes |
| Correct recent boundaries | During those same batches |
| Summarize | After closure and the correction period |
| Apply retention | Periodic cleanup worker |

These timings are tuning parameters.

Segment creation follows evidence; LLM execution follows batching. Provisional boundaries can be created promptly without running the model for every event.

## 3. Internal Contexts, Project Folders, Terminal Capture, and Overall Workflow

### 3.1 Segments and Contexts Are Internal

Segments and contexts should be internal mechanisms.

The user sees:

- Files.
- Virtual folders.
- Useful summaries.
- Tasks.
- Answers.

The user should not have to manage segment IDs.

However, users should be able to correct results:

- “This activity belongs to Fountain.”
- “Forget this.”
- “Exclude this application.”

The internal structure can remain invisible.

### 3.2 How the LLM Decides Segments and Contexts

Definitions:

- **Context:** a recurring subject, such as “Core development.”
- **Segment:** one continuous stretch of activity concerning that subject.

| Time | Activity | Segment | Context |
|---|---|---|---|
| 14:00 | Editing Core backend | S1 | Core |
| 14:05 | Testing its SQL query | S1 | Core |
| 14:06 | Sending sponsorship email | S2 | Fountain |
| 14:07 | Returning to backend | S3 | Core |

S1 and S3 share a context but remain separate segments.

The backend stores activities first. Periodically, it gives the LLM a bounded batch together with a few candidate contexts:

    Existing contexts:
        C1: Core — local assistant development
        C2: Fountain — hackathon organization

    Current segment:
        S1, context C1, debugging database storage

    New activities:
        A10: SQL query in Core project directory
        A11: Sponsorship email about Fountain
        A12: Editing Core backend again

Ask the model to return a structure such as:

    {
      "groups": [
        {
          "activity_ids": ["A10"],
          "context_id": "C1",
          "continue_segment_id": "S1"
        },
        {
          "activity_ids": ["A11"],
          "context_id": "C2",
          "continue_segment_id": null
        },
        {
          "activity_ids": ["A12"],
          "context_id": "C1",
          "continue_segment_id": null
        }
      ]
    }

The backend validates membership and chronology, then performs the database updates.

When no existing context fits, the model can propose a new context with a short label and description.

When evidence is insufficient, it returns “unassigned.”

Do not force every activity into a context or create a new context for every unfamiliar sentence.

Use reliable identifiers before semantic judgment. A project path is strong evidence; switching from VS Code to a terminal is not necessarily a context switch.

Allow recent assignments to be revised as more evidence arrives.

### 3.3 Physical Projects and Virtual Folders

The existing `Folder` table remains for virtual folders. It should not also represent physical project roots.

Retain `File.path` and introduce a small `Project` record:

    Project
        id
        root_path
        name
        description         optional

For a simple first version, add nullable `File.project_id`.

Derive each file’s relative path from the project root:

    Project root:
        /home/hakan/Core

    File:
        path: /home/hakan/Core/backend/storage.py
        project_id: 1

    Derived relative path:
        backend/storage.py

Not every watched directory is a project:

    ~/Downloads
        Watched source, possibly mixed subjects

    ~/Projects/Core
        Watched source and coherent project

Watch roots remain configuration. Project membership describes meaning and structure.

Let the user mark a folder as a project, with automatic detection offered as a suggestion later.

When answering a project question:

| Context supplied to LLM | How to obtain it |
|---|---|
| Project name and short description | `Project` |
| Relevant directory outline | Relative paths of project files |
| Relevant content | Existing `Chunk` retrieval |
| Related implementation files | Imports/references, when supported |
| Recent work | Relevant segment/activity records |

Do not send the whole repository. Retrieve relevant chunks, then expand to a few related files.

The existing `Link` can represent file relationships.

If the system later needs to distinguish imports, explicit references, and semantic similarity, add a relationship type or separate typed relation storage.

Sharing a directory alone does not prove dependency.

A project and a context are different:

- A physical project is a durable resource grouping.
- An activity context can span code, browser pages, and terminal work.

### 3.4 Following Terminal Commands

For accurate command tracking, prefer shell integration over recognizing terminal text.

Collect a completed-command event such as:

    {
      "type": "terminal.command_completed",
      "data": {
        "shell_session_id": "session-abc",
        "command": "pytest tests/test_storage.py",
        "cwd": "/home/hakan/Core",
        "exit_code": 1,
        "duration_ms": 1200
      }
    }

The working directory is particularly useful for associating activity with a physical project.

| Method | What it provides | Limitation |
|---|---|---|
| AT-SPI terminal text | Visible commands/output when exposed | Cannot reliably distinguish typed, executed, and printed commands |
| Shell integration | Commands, working directory, completion status | Requires shell-specific integration |
| Controlled terminal/PTY integration | Command-associated output as well | More implementation work; limited to integrated sessions |

For Bash, prompt hooks such as `PROMPT_COMMAND` can participate in completion tracking.

A robust implementation must:

- Preserve existing hooks.
- Capture exit status before other commands overwrite it.
- Handle history and session details.

Bash history alone is not a reliable live event feed: saving can occur at shell exit, and history settings can omit commands.

VS Code shell integration demonstrates command and working-directory detection. It is a possible integration route for its terminal.

Start by collecting command metadata, not unlimited output.

Shell hooks do not automatically capture stdout/stderr. Later, add bounded output through an integration that can associate it correctly with commands.

Store commands as temporary `Activity` records:

- Repeated navigation can be compacted.
- Failures and test/build commands can receive higher processing priority.
- Commands are evidence, not proof of successful effects.
- Background jobs should not be treated as continuous foreground attention.
- Redact credentials before persistence.
- Do not collect interactive password input.

A captured command must never be automatically executed by the LLM.

### 3.5 Database Plan

| Table/model | Status | Responsibility |
|---|---|---|
| `File` | Existing | User files only; add optional project membership |
| `Chunk` | Existing | Retrieval locations within user files |
| `Folder`, `FolderFile` | Existing | Virtual folders |
| `Link` | Existing | Relationships between user files |
| `Project` | Proposed | Physical project root and description |
| `BrowserResource` | Proposed | Browser resource identity, structured content, hash, retention |
| `Activity` | Proposed | Temporary observations; optional file/browser/project references |
| `Context` | Proposed | Stable internal subject ID, label, short description |
| `Segment` | Proposed | Ordered stretch of activity, context reference, summary, expiry |
| `BrowserChunk` | Later, if needed | Retrieval chunks for retained browser content |

The earlier plain `context_key` proposal minimized tables.

Given automatic context creation and revision, a small `Context` table is cleaner: labels can change without breaking identity. Use its ID as the segment’s context reference.

Keep temporary SQL queries and terminal commands in `Activity.data`. Do not create `File` entries for them.

Segment summaries can remain in `Segment.summary`.

Standalone generated notes or tasks will eventually need separate storage if users can accept, edit, or retain them independently. They should not disappear with an expired segment.

The `Chunk` table needs access to corresponding extracted text through the existing extraction/cache mechanism; it currently stores offsets, not content.

### 3.6 Processing Workflow

| Incoming information | Immediate work | Later processing |
|---|---|---|
| New tracked file | Register and queue ingestion | Parse, chunk, embed |
| Saved file change | Debounce and compare hash | Reindex only changed content |
| File becomes active | Add activity referencing `File` | Assign context/segment |
| Browser resource captured | Normalize, compare hash, update resource | Index if retained and useful |
| Browser action | Add activity referencing resource | Assign context/segment |
| Desktop transient text | Debounce, filter, deduplicate | Assign context/segment |
| Terminal command completes | Store sanitized command metadata | Associate project/context |
| Segment closes | Mark summary pending | Summarize useful evidence |
| Content expires | Apply retention policy | Remove dependent search entries where applicable |

At startup:

1. Load the existing index.
2. Start watchers.
3. Reconcile files.
4. Queue new, changed, or failed files.

Do not re-embed all files.

Full ingestion is primarily for newly added directories. Ordinary saves trigger incremental work.

Changing the embedding model or chunking configuration may require rebuilding affected indexes.

### 3.7 When to Invoke the LLM

These are starting policies to benchmark on the target CPU:

| Situation | LLM? | Input |
|---|---|---|
| Every keystroke/focus event | No | — |
| File parsing and embeddings | No generative LLM required | File content |
| Obvious project association | Usually no | Paths/identifiers |
| Ambiguous segment/context assignment | Yes, batched roughly every 1–2 minutes when pending work exists | Bounded activities and candidate contexts |
| New context proposal | During the grouping call | Unmatched activities |
| Closed segment worth summarizing | Yes, after recent corrections settle | Segment evidence |
| Suggested tasks | Optional, after a meaningful segment | Evidence of commitments/actions |
| User question | Yes | Retrieved file/browser/activity evidence |
| Retention cleanup | No | Expiry and retention flags |

Run one background generation job initially and prioritize user questions.

The batching interval controls computation; it does not define segment boundaries.

A 30-second email interruption can become a separate segment even when processed inside a two-minute batch.

## References

- Bash interactive behavior:
  https://www.gnu.org/software/bash/manual/html_node/Interactive-Shell-Behavior.html
- Bash history:
  https://www.gnu.org/s/bash/manual/html_node/Bash-History-Facilities.html
- VS Code terminal shell integration:
  https://code.visualstudio.com/docs/terminal/shell-integration
