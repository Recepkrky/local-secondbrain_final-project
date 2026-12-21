# Backend servers

| Entry point | What it is |
| --- | --- |
| `python -m backend.server.main` | **The desktop backend** (this document): stdin/stdout JSON lines; runs the watcher, activity and media tracking, and the browser extension's receiver |
| `python -m backend.server` (`http.py`) | The browser extension's HTTP receiver on `127.0.0.1:8000` (`SECOND_BRAIN_PORT`) alone, without the app; the desktop backend runs the same receiver itself |
| `python -m backend.server.desktop` | An earlier read-only stdin/stdout server (status, files, search, recent activity and browser items); the desktop app no longer starts it, and it is to be folded into `main.py` |

# stdin/stdout backend

The desktop app (`desktop/`, Tauri) starts the Python backend as a child process and
talks to it with **JSON lines**: one JSON object per line, UTF-8, on the process's
stdin (app → backend) and stdout (backend → app); the app uses no port. (The only port is
the browser extension's receiver, `127.0.0.1:8000`, which the same process runs.) When the
app closes the backend's stdin, the backend stops.

One process runs everything: requests, the file watcher (`backend/fileTrack`), activity
tracking and media tracking (`backend/activity/desktop`), and the browser extension's HTTP
receiver (`http.py`, on its own thread). Requests are read and answered
on their own threads; on macOS the main thread runs the run loop that receives what
Spotify and Music announce.

```bash
python -m backend.server.main                     # what the app starts (from the project root)
python -m backend.server.client                   # type requests by hand, see every message
python -m backend.server.client --no-tracking     # client options are passed to the server
```

Options: `--database PATH`, `--index-dir PATH`, `--watch FOLDER` (default
`backend/fileTrack/core/`), `--no-watch`, `--no-tracking` (no window or media tracking),
`--no-media` (windows only), `--no-browser` (no receiver for the browser extension),
`--browser-port PORT` (default `SECOND_BRAIN_PORT` or 8000). Run only one watcher at a
time: the server or `python -m backend.fileTrack.main`, not both.

Only one server per database records (watches files, tracks windows and media, receives the
browser extension's captures): the first one takes a lock, and a second one, say the terminal client next to the app, starts with recording
off (`status` shows `"state": "off"` and the reason) but still searches, answers and shows the
recorded history. Two recorders used to write every window span twice.

## Segments and contexts

The recording server also groups the recorded activity into **segments** (one stretch of related
work) and **contexts** (a project or interest segments come back to), with `backend/context`
(design in main_plan.md section 6). Segmentation runs at startup and in batches of new rows
(32 notifications or 20 seconds after the first), with five-minute session-close housekeeping.
These background passes do not assign contexts. Context assignment and LLM review run hourly
through the shared queue, or on manual contexts.refresh. Manual runs leave the latest segment
out, and ongoing segments wait until they close.
Contexts it opens are `provisional` until the user confirms them; the user's renames, merges, and
moves are never undone by later runs.

- **Clean** (`items.py`). Core's own window, system and player windows, idle spans, titles that
  say nothing ("New Tab") and window switches under 5 s are noise (`assignment_reason`
  `noise: …`) and are not read again. The trackers keep every span, so the originals stay in the
  source tables. Titles lose notification counts, browser and profile suffixes, terminal spinners
  and sizes, and page numbers; a browser capture rewrites the window that shows the same page.
  File events (the watcher indexing, moving, or deleting files) are noise too (`noise: file
  event`): they are not the user's activity, so they neither form segments nor keep a session
  open (migration `files_out_of_contexts_v8` took the earlier ones out, with a copy first).
- **Sessions** (`flow.py`). 45 minutes without recorded activity close a session. Work that comes
  back sooner, after a break away from the computer, continues the same session, so one project
  stays one segment (on the real history: 16 → 11 segments of the main project).
- **Segments.** Average-linkage clustering of bge-small embeddings inside a session at 0.60, with
  +0.10 for pages of one site used back to back. A group seen for less than 60 s joins another
  only at 0.70, unless they are pages of one site used back to back: the English model rates short
  titles in the same language alike whatever they mean ("Vodafone: Kişiler" and
  "kisisel-bellek: python …" score 0.66). A project folder, repository, document or playlist
  stays in one segment; a shell in the home folder joins the session's project.
- **Contexts.** A segment's main anchor joins that anchor's context, and a different anchor never
  joins by similarity; otherwise a centroid similarity of 0.70 that leads the runner-up by 0.03
  joins that context; a segment of 10 minutes opens one; shorter ones wait and are looked at again
  on every run. A context's centroid and anchors come only from the segments that define it (the
  anchor rule, the segment that opened it, the user's moves): a segment that joined by similarity
  is shown in the context but does not pull it towards itself, so one wrong join does not make the
  next ones easier.
- **Local model check** (`review.py`; hourly through the queue below, and on `contexts.refresh`).
  Up to six closed segments per run, each one once, largest first: those that joined a context by
  similarity with a score under 0.85, and unassigned ones that score at least 0.50 against some
  context. Gemma gets up to five titles of the segment and of the three closest contexts and
  answers with one of them or none (structured JSON). It can take a segment out of its context
  (the pipeline then leaves it unassigned) or confirm it; it can move a segment only into the
  context the embeddings also rank first, since on the real history the small model often picked
  a wrong one of several. Its verdicts are kept in `segments.decisions` and never shape a context.
  On a copy of the real history it asked 36 questions (median 2.4 s each); on the labelled
  scenarios context F rose from 0.89 to 0.92.

## Queue and schedules

The recorder persists its next deadlines in SQLite. The first opportunities are
one hour after initialization for review and two hours for opt-in assistance.
Restart preserves phase, skips missed slots and never runs automatic review on
startup. Delayed ticks coalesce. Duplicate live jobs share a key. An interrupted
check asks the remaining segments at the next opportunity. In-memory requests do not
replay. Manual refresh is explicit user work. There are no idle or evidence triggers.

One worker runs generative jobs in this order, with aging to protect waiting work.

1. User chat, explicit review and dependent tools.
2. Segment correction followed by context assignment.
3. Index-triggered link validation and email reminder extraction (`LINK`).
4. Optional local recap drafts.

Cancellation is cooperative between operations. A running model call finishes
before another starts. Aging raises effective priority one level per minute, with
a normal priority turn after aged work. Memory budgets are estimates. Background
work waits for available RAM above `CORE_RESERVE_MIB` (768) plus a 256 MiB margin,
the unloaded GGUF size and a context cache estimate (`CORE_KV_KIB_PER_TOKEN`, 128).
`CORE_MAX_RSS_MIB` (0 disables it) checks projected process RSS. Resident allocations
include loaded models. The model runs on the GPU when it can (`device`: `unloaded`, `gpu-offload` or
`cpu`). On a Mac the GPU shares RAM, so the same estimate applies; with an NVIDIA GPU,
`nvidia-smi` adds its free memory and utilization, and optional work also waits for free VRAM.
These checks do not impose OS limits.

Index completion stores one pending request per file version. Repeated changes replace
the request. The recorder retrieves candidates and supporting passages from existing
FAISS vectors. Every pair at cosine similarity >= 0.60 receives an independent boolean
LLM decision using up to 640 characters from each selected chunk. Every positive decision
can become a suggested link after source hashes and chunk IDs are rechecked. Small queued
groups continue until all candidates are processed; there is no total link-count cap. Explicit decisions take precedence. Unfinished
requests are recoverable on restart. Cancellation or failure suppresses further
automatic attempts for that file version during the current process. Links reference two file IDs. Browser relationships
would need typed resource endpoints and capture/version references.

The retired recap generator, preference, and RPC endpoints have been removed.
The two-hour assistance schedule uses the For you workflow below.

## Proactive "For you" insights

The `backend/insights/` package (`memory.py`, `signals.py`, `plan.py`, `store.py`, `replay.py`) predicts helpful cards from segment and context memory (`summaries` and `insights` tables, migration `insights_v6`). Settings live in `runtime_state`: `insights.auto` (default `true`) and `insights.web` (default `false`).

- **Memory (`memory.py`).** Closed segments with ≥ 5 active minutes are summarized by the local LLM (`ASSIST`, ≤ 2 sentences citing numbered items, ≤ 12 model summaries/hour, gated by `budget()`); shorter closed segments get a deterministic summary of their top 3 titles. Context summaries are rebuilt from their newest ≤ 8 segment summaries when ≥ 2 new ones exist and the previous rebuild is ≥ 3 hours old (≤ 4 sentences citing segment summaries). Re-summarization runs only when `input_hash` changes.
- **Signals (`signals.py`, Python only).** Three deterministic signals return `{signal, contextId, strength, facts, candidates}`:
  - `returned`: latest segment's context had no segment for ≥ 5 days before it.
  - `long_running`: ≥ 30 active minutes on ≥ 3 distinct days in the last 10 days, with no insight card for that context in the last 3 days.
  - `resurface`: indexed files opened/edited or reading captures with text last seen ≥ 14 days ago with ≥ 3 minutes spent on them then, scored by `similarity × log(1 + days) × log(1 + engagement_minutes)` using `bge-small` vectors (threshold `0.70`, top 3).
  - TODO: add a `stuck` signal (many short visits to similar pages) and reminder-linked signals.
- **Planner → Executor → Writer + Validator (`plan.py`).** In the recording backend (`insights.auto` on, `budget()` allowed, `ASSIST` priority), triggers run when the newest segment's context changes, on a new `returned` signal, and once per local day on first activity (for `long_running`), subject to ≤ 3 cards/hour, ≤ 10/day, 24 h cool-down per `(context, signal)`, and mute keys (`insights.mute:<contextId>:<signal>`). The planner outputs one `Strict` JSON deciding `skip`, `need`, `why`, and 0–2 actions (`read(ref)`, `search_local(query)`, `timeline(contextId)`, or `search_web(query)` only when `insights.web` is enabled and `CORE_SEARCH_ENDPOINT` is configured). Python executes local tools with hard size limits (≤ 3 hits, ≤ 400 chars/passage). `search_web` is **never** run automatically: it stores a `needs_approval` card and runs only on `insights.approve_web` (`USER` priority), with web text strictly untrusted (summarized by the writer only, never fed back to the planner). The writer produces 1–4 sentences citing numbered sources; Python clips overly long strings/lists before validation, drops out-of-range source numbers and unsourced sentences, and records empty/skipped/failed runs once in `insights.failed:<dedupe_key>` with `input_hash` so identical inputs are never retried. Automatic runs also stop at 4 planner attempts per hour (cards plus failed or skipped attempts: each is a model call), and a key that failed or was skipped waits 3 hours before an automatic retry even when its input changed (a live context's input changes every few minutes). A cited source must share a word of four or more letters with the sentence (sources without such words are kept); otherwise the citation is dropped, and a sentence left without sources is dropped. A planner `need` that asks the user something counts as a skip. Inline citation forms such as `[1]` and `(source 1)` are removed from the text. Memory summaries are refreshed at most every 10 minutes (or on a context change), and the full signals (`resurface` scans files and captures) are computed only when a trigger may fire.
- **Evaluation CLI (`replay.py`).** Run `python -m backend.insights.replay --day YYYY-MM-DD --out <csv path> [--fake]` to copy the database read-only, walk the day's segments in time order, print signals, planner JSON, executed actions, cards, and validation drops, and write a CSV (`time, context, signal, need, title, body, sources, useful, comment`) for manual labelling. Never modifies the database and never runs web search.

## Reminders and suggestions

Reminders (`reminders`) and pending/decided suggestions (`reminder_suggestions`) are stored in SQLite (UTC timestamps in the database, local ISO 8601 with UTC offset on the wire; migration `reminders_sources_v10` rebuilt both tables to add `calendar` and `course` to `source_kind`). Four settings live in `runtime_state`: `reminders.fromEmail`, `reminders.fromVideos`, `reminders.fromCalendar`, and `reminders.fromCourses` (all default `true`).

- **Due and missed reminders.** In the recording backend, a 30-second check finds active reminders with `due_at <= now` (all-day ones from 09:00 local) and `notified_at IS NULL`, stamps `notified_at`, and emits `reminders.due` with `"missed": false`. At startup, reminders that became due while Core was closed are emitted once as `reminders.due` with `"missed": true`. Completing a repeating reminder (`daily` +1 day, `weekly` +7 days) advances `due_at` to the next occurrence and clears `notified_at` instead of marking it `done`.
- **Email suggestions (local LLM, queued).** When `reminders.fromEmail` is enabled, each new `gmail` or `outlook` `email_viewed` (`source_kind: "email"`) or `email_send_clicked` (`source_kind: "email_sent"`) capture queues a job on the shared queue with key `reminder-email-<captureId>` and priority `LINK` (after user chat and segment review). At startup, unprocessed Gmail and Outlook captures from the last 14 days are queued the same way. Each call runs Gemma 4 E2B via `backend/AI/tools.py` (`structured`, ~2–5 s per call on the Mac GPU) with a body trimmed to ~2500 characters and the capture's local reference date/weekday. Every extracted item (at most 3) is validated in Python: overly long fields are clipped before validation, `quote` must be an exact whitespace-normalized substring of subject + body, dates must parse and fall between the reference date and +400 days and not before today (a timed item not before now: the startup backfill reads mails viewed days ago), and times must parse if present. Sign-in and verification-code mails are skipped without a model call, and so is a mail opened again (a new capture with a `messageId` already read). Each capture is recorded once in `runtime_state` under `reminders.email:<captureId>` (`ok`, `skipped` or `error`, with the `messageId`) so failed or invalid model responses are never retried on every tick. Valid items become pending suggestions deduplicated by `dedupe_key`; accepted or dismissed suggestions are never recreated.
- **Google Calendar suggestions (rules, no LLM).** When `reminders.fromCalendar` is enabled, each `google_calendar` `events_viewed` or `event_viewed` capture is processed immediately on arrival (no queue, no LLM): non-declined events starting in the future create (within the next 7 days for a day/week/month view, `events_viewed`, so opening the calendar does not suggest every recurring event; within 30 days for an event the user opened, `event_viewed`; all-day events from today) pending `meeting` suggestions (`source_kind: "calendar"`, `dedupe_key: "calendar:<eventId>:<start date>"`) with location/calendar in the note. Moving an event to a new date creates a new suggestion; dismissed suggestions never return.
- **Course site / Moodle suggestions (rules, no LLM).** The `moodle` extension adapter is not registered at present: the configured host (`obs.yildiz.edu.tr`) is YTU's student information system, not Moodle, so nothing would be captured; the rules below apply once a Moodle (or adapted) course site is registered. When `reminders.fromCourses` is enabled, each `moodle` `deadlines_viewed` or `activity_viewed` capture is processed immediately on arrival (no queue, no LLM): assignments and quizzes with a due/close date in the future up to 120 days create pending `deadline` suggestions (`source_kind: "course"`, title `"<activity> — <course>"`, note = submission status, `dedupe_key: "course:<eventId or cmid>:<due date>"`). Items whose status indicates submission (English or Turkish labels such as `"Submitted for grading"`, `"Notlandırma için gönderildi"`, `"Tamamlandı"`) are skipped, and when a later capture reports an activity as submitted, any still-pending suggestion for it is dismissed automatically (`status: "dismissed"`, `decided_at` set) without touching already-accepted reminders.
- **YouTube suggestions (rules, no LLM).** In the recording backend, when `reminders.fromVideos` is enabled, two rule checks run once at startup and every 6 hours:
  - *Watch later backlog:* if ≥ 2 videos were saved to Watch later in the last 30 days and not watched afterwards (`completed: true` or `watchedSeconds >= 80%` of `durationSeconds`), one weekly suggestion (`watch_later:<ISO week>`) is created ("N saved videos are waiting", titles in the note, default due coming Saturday 10:00 local).
  - *Continue watching:* a `video_watched` capture with 20%–80% progress and no later viewing of the same `videoId` within 2 days (and not completed later) creates, once those 2 days have passed, one suggestion per video (`continue:<videoId>`, `"Continue: <title> (stopped at mm:ss)"`).
- **Privacy.** All reminder extraction and rules run locally on this computer; nothing leaves the machine.
- **TODO (OS notifications).** `reminders.due` is currently surfaced as an in-app banner/toast in the desktop UI. Native OS notifications (via a Tauri notification plugin or macOS UserNotifications bridge) are left as a follow-up.

## Watched paths

From the watched root down, load each directory's optional `.gitignore`, then
`.coreignore`. Later matching lines and deeper files take precedence. Negation
requires traversable parents. Use `assets/*` and `!assets/keep.png` for an exception,
or `assets/` to exclude the entire tree from Core while leaving Git unchanged.
Hidden entries, dependency/cache folders, temporary files and unsupported formats
remain excluded. Startup and rule changes reconcile SQLite and FAISS. Newly
excluded files lose their active file, chunk, link and vector entries. Physical
files and historical events remain. Removing the exclusion queues reindexing.

## Messages

| Kind | Direction | Shape |
| --- | --- | --- |
| request | app → backend | `{"id": 1, "method": "search", "params": {"query": "docker"}}` |
| response | backend → app | `{"id": 1, "result": {...}}` |
| error | backend → app | `{"id": 1, "error": {"code": "invalid_params", "message": "..."}}` |
| event | backend → app | `{"event": "file.event", "data": {...}}` (no `id`, nobody asked) |

- `id` is a number or a string chosen by the app; the response carries the same `id`.
  Responses can arrive **in a different order** than the requests (two requests run at
  once), so match them by `id`. `params` is an object and may be left out.
- stdout carries only these messages. Logs and errors go to stderr; any stray print is
  redirected to stderr too, so every stdout line is valid JSON.
- At most 16 requests wait or run at once; more are answered with `busy`.
- Times are ISO 8601 in the computer's local time **with its UTC offset**, e.g.
  `2026-10-28T18:12:01+03:00`. The offset keeps durations and comparisons right across
  daylight saving or time zone changes; parse them as dates, not as plain strings.
  (History saved before this change is in UTC, `+00:00`, and parses the same way.)

## Methods

| Method | Params | Result |
| --- | --- | --- |
| `status` | — | `files` (count per index status, e.g. `{"indexed": 16}`), `chunks`, `browserResources`, `watching`, `tracking`, `media`, `browser` (the extension's receiver: `state`, `port`), `contexts` (the segment builder: `state`, `lastRun`, `error`) |
| `search` | `query` (non-empty string), `k` (1–50, default 5) | `results`: files ranked by meaning, each with its best passage; `warnings` |
| `ask` | `query` (non-empty string), `k` (1–10, default 5), `files_only` (default `true`), `history` (earlier `{question, answer}` pairs of the conversation, default `[]`; the last 3 are used), `general` (default `false`; `true` skips the files and returns only the model's own answer, `basis: "general"`) | `answer`: written by the local LLM (Gemma 4 E2B, `backend/AI/llm.py`) from the best `k` passages, citing them as `[1]`; `sources`: the numbered passages (file, page or heading, score, text); `cited`: the numbers the answer uses; `basis`: `files`, `general` (the model's own knowledge, only with `files_only: false`, when the files do not cover the question) or `none` (not found). Takes about 1–3 s on a Mac GPU (Metal), a few seconds more on a CPU; `unavailable` if the GGUF model is not downloaded |
| `notes.list` / `notes.count` | — | `notes` (title, `format` `md`\|`txt`, body, takeaways, category, pinned, `version`), `warnings`, `folder` / `count` |
| `notes.save` | `title`, `format`, `body`, optional `takeaways`, `category`, `pinned`; `id` + `version` to change a note | the note; writes `<title>.note.<format>` in the notes folder (`~/Documents/Core/Notes`, or `CORE_NOTES_DIR`), refuses when the file changed on disk; the first save adds the folder to the watched locations unless a watched folder holds it |
| `notes.delete` | `id`, `version` | `{"deleted": true}` |
| `settings.get` / `settings.update` | — / any of the general preferences (`workspaceName`, `language`, `sendKey`, `reducedMotion`, `filesOnly`, `model`, `creativity`, `autoNotes`, …) | `settings` (all preferences) and, for `get`, `initialized` (whether the backend has saved them yet). Saved in `~/.config/core/settings.json` (or `$XDG_CONFIG_HOME/core`), validated, written atomically with owner-only permissions; an unknown key or a wrong type is refused, so a new frontend setting needs a default in `backend/server/settings.py` |
| `models.list` / `models.select` | — / `provider` (`builtin` \| `ollama`), `model` | the current `selection`, local Ollama `models` (only local text-generation models are `usable`; cloud models are not) and `ollamaError` when Ollama is not running; `select` saves the choice in the same settings file |
| `files.list` | `limit` (1–1000, default 100), `offset` (default 0), `status` (optional, e.g. `"indexed"`, `"failed"`; `"pending"` includes the file being processed) | `total` and `files`: every file the watcher knows, by path (ignoring case) |
| `files.recent` | `limit` (1–500, default 20) | latest file events, newest first |
| `files.watch.list` | — | `roots` (watched folders with `exists`, `indexedCount`, `hasGitignore`, `gitignoreInheritedFrom`, `hasCoreignore`, `coreignoreRuleCount`) and `files` (individually watched files); `readOnly` is `true`, with a `reason`, where this backend does not watch (another one records): then the saved locations are shown but cannot be changed here |
| `files.watch.add` | `paths` (list of folder or file paths) or `path` | same as `files.watch.list`, plus `added`, `removedFiles`, `queued`; persisted in `runtime_state` |
| `files.watch.remove` | `path` | same as `files.watch.list`, plus `removedFiles`, `queued`; drops indexed entries without touching disk |
| `files.ignore.get` | optional `root` (watched folder) | `folder`, `path` (`<folder>/.coreignore`), `exists`, `content`, `rules`, `gitignore` (`path`, `exists`, `inheritedFrom`), `defaults`; `unavailable` when file watching is off |
| `files.ignore.set` | `content` (empty removes `.coreignore`), optional `previous`, optional `root` | same fields as `files.ignore.get`, plus `removed` and `queued` |
| `files.ignore.add` | `path`, optional `root`, optional `kind` (`"file"` or `"dir"`) | adds an exclusion via `.coreignore` (or drops an explicit `!` override), drops indexed entries, returns `removed`, `queued`, `ignore` |
| `files.ignore.unignore` | `path`, optional `root`, optional `kind` (`"file"` or `"dir"`) | removes an exact `.coreignore` rule or adds a `!` override (including over `.gitignore`), queues for indexing |
| `files.ignored.list` | optional `root`, `limit` (1–1000, default 500) | `items` (excluded files and directories with `source`, `pattern`, `line`), `total`, `truncated` |
| `activity.recent` | `limit` (1–500, default 20) | latest focus spans, newest first |
| `media.recent` | `limit` (1–500, default 20) | latest media spans (what Spotify or Music played), newest first |
| `browser.recent` | `limit` (1–500, default 20) | latest pages and items captured by the browser extension, newest first (times in UTC with `Z`, as the extension sends them) |
| `media.now` | — | `playing`: what plays right now, one entry per player (title, artist, album, `started_at`, `seconds` so far), empty while paused; `media` |
| `tracking.pause` | — | `{"tracking": {...}, "media": {...}}`; pauses window and media tracking: open spans end with `pause`, nothing is recorded until resume |
| `tracking.resume` | — | `{"tracking": {...}, "media": {...}}`; a track still playing starts a new media span |
| `contexts.list` | — | `contexts` (not archived, most recent first): `id`, `name`, `nameSource` (`anchor` a project folder or repository, `title`, `model`, `user`), `status` (`provisional` or `active`), `segments`, `seconds`, `days`, `firstAt`, `lastAt`, `anchors` (e.g. `folder:core`), `inProgress`; `unassigned` (`segments`, `seconds`: all segments without a context); `job` (as in `status`) |
| `contexts.segments` | `contextId`, or `unassigned: true`; `limit` (1–500, default 50) | `segments`, newest first: `id`, `contextId`, `title`, `status` (`active` while its session goes on, then `closed`), `startedAt`, `endedAt`, `seconds`, `anchor`, `assignment` (`method`: `rule`, `similarity`, `new`, `user`; `reason`), `items` (the most used windows, pages, and files: `text`, `label`, `seconds`), `music` |
| `contexts.rename` | `id`, `name` (1–120 characters) | `{id, name}`; the name is the user's from now on |
| `contexts.confirm` | `id` | `{id, status: "active"}` |
| `contexts.merge` | `id`, `into` | `{id, moved}`: the segments of `id` move to `into`, and `id` is removed |
| `segments.move` | `id`, `contextId` (a context, or `null` for a new context of its own) | `{id, contextId}` |
| `contexts.refresh` | — | Queued as user work: builds segments now, then the local model checks up to six decisions. Returns `changed`, the run's counts (`segments`, `open`, `assigned`, `unassigned`, `reconsidered`, `contextsOpened`, `contextsRemoved`, `noise`) and `review` (`checked`, `confirmed`, `moved`, `removed`, `unclear`); `unavailable` where this backend does not record |
| `jobs.status` | — | Active jobs, recent completions, progress, errors and estimated resources |
| `jobs.cancel` | `id` | `cancelled` records whether cancellation was requested |
| `links.list` | — | Up to 200 file relationships with paths, versions, chunk IDs, explanation and decision |
| `files.browse` | optional absolute `path`, `query`, `offset` | Real folders/files within watched locations, breadcrumbs, parent and paginated entries (200/page). No path lists watched roots and individually tracked files. Includes unindexed and ignored files without changing indexing rules. |
| `files.preview` | absolute `path` | Read-only text/Markdown (first 1 MB), raster image/PDF (up to 8 MB), or current-version indexed text for other documents. Unsupported formats return a message. Preview never invokes OCR or the LLM. |
| `links.passages` | `source`, `target`, `versions` | Re-read both supporting passages with source hash checks |
| `links.decide` | `source`, `target`, `versions`, `decision` | Accept or reject with `accepted` or `rejected` |
| `reminders.list` | optional `from`, `to` (local ISO dates `YYYY-MM-DD`), `includeDone` (bool, default `false`) | `reminders` (local ISO times with UTC offset, `sourceKind`, `sourceRef`, `sourceQuote`) |
| `reminders.overdue` | — | `reminders`: announced (`reminders.due` was sent) but not done; the app asks for them when it connects, since the startup `reminders.due` event can come before the window listens |
| `reminders.create` | `title` (1–200 chars), optional `note` (≤ 2000), `due` (local ISO datetime or `YYYY-MM-DD`, or `null`), `allDay` (bool), `repeat` (`once` \| `daily` \| `weekly`) | `reminder`; emits `reminders.updated` |
| `reminders.update` | `id` + any of `title`, `note`, `due`, `allDay`, `repeat` | `reminder` (changing `due` clears `notified_at`); emits `reminders.updated` |
| `reminders.complete` | `id`, `done` (bool) | `reminder` (repeating reminders advance `due` by +1 day or +7 days and clear `notified_at`); emits `reminders.updated` |
| `reminders.delete` | `id` | `{"id": ..., "deleted": true}`; emits `reminders.updated` |
| `reminders.import` | `items` (legacy localStorage list) | `{"imported": n, "skipped": m}` (creates with `sourceKind: "import"`, skips exact duplicates); emits `reminders.updated` if any imported |
| `reminders.suggestions` | — | `suggestions` (pending suggestions, newest first, with `kind`, `sourceKind`, `sourceTitle`, `sourceQuote`, `sourceRef`) |
| `reminders.accept` | `id` + optional edited `title`, `note`, `due`, `allDay`, `repeat` | `{"reminder": ..., "suggestion": ...}` (links `reminder_id` and marks suggestion `accepted`); emits `reminders.updated` |
| `reminders.dismiss` | `id` | `{"suggestion": ...}` (marks suggestion `dismissed`; `dedupe_key` prevents recreation); emits `reminders.updated` |
| `reminders.settings.get` / `reminders.settings.set` | — / optional `fromEmail`, `fromVideos`, `fromCalendar`, `fromCourses` (booleans) | `{"fromEmail": bool, "fromVideos": bool, "fromCalendar": bool, "fromCourses": bool}`; `set` emits `reminders.updated` |
| `insights.list` | optional `status` (string or list), `contextId`, `limit` (1–200, default 50), `offset` | `insights` (newest first, with cited `body`, numbered `sources`, `why`, `need`, `status`, `feedback`, `noteId`) and `total`; hides `needs_approval` when `insights.web` is off |
| `insights.refresh` | optional `contextId` | Queued (`USER` priority): updates recent memory and runs signals/planner/writer for the current (or requested) context; emits `insights.updated` if created |
| `insights.feedback` | `id`, `value` (`useful` \| `not_useful` \| `not_now` \| `mute`) | `{"insight": ..., "muted": bool}` (`mute` stores `insights.mute:<contextId>:<signal>`); emits `insights.updated` |
| `insights.dismiss` | `id` | `{"insight": ...}` (`status: "dismissed"`); emits `insights.updated` |
| `insights.approve_web` | `id` | Queued (`USER` priority): runs the exact approved `webQuery` via `CORE_SEARCH_ENDPOINT` and completes the card through the writer; emits `insights.updated` |
| `insights.save` | `id` | `{"insight": ..., "note": ...}`; writes `<title>.note.md` with body and numbered `## Sources` via `backend/server/notes.py`, stores `noteId`, sets `status: "saved"`; emits `insights.updated` |
| `insights.settings.get` / `insights.settings.set` | — / optional `auto`, `web` (booleans) | `{"auto": bool, "web": bool}` (`auto` defaults `true`, `web` defaults `false`); `set` emits `insights.updated` |
| `insights.stats` | — | Counts by signal, feedback, status, and memory summaries (for evaluation) |
| `tools.run` | `query`, optional `approvedWebQuery` | Answer with sources or `approvalRequired` for the exact web query |
| `shutdown` | — | `{"stopped": true}`, sent after the last span and file results are saved; then the process exits |

Chat's `/tools ` mode allows up to four read-only calls and a final answer.
Allowed tools retrieve passages, read status and recent file events, or search a
configured SearXNG JSON endpoint (`CORE_SEARCH_ENDPOINT`, HTTPS or loopback HTTP).
Web access requires approval of the exact query. Only the approved query and
format parameter are sent. There is no MCP, shell execution or application write tool.

`watching` is `{"state": "starting" | "running" | "failed" | "stopped" | "off", "folder": ...}`.
`tracking` is `{"state": "running" | "paused" | "unavailable" | "stopped" | "off", "warnings": [...]}`,
with a `reason` when it is unavailable (e.g. no Linux source yet). `media` has the same
states (without `warnings`).

A search result:

```json
{"file_id": 7, "path": "/Users/me/notes/offside.txt", "name": "offside.txt", "score": 0.8544,
 "chunk": {"id": 70, "index": 0, "page": null, "heading": null, "text": "The offside rule: ..."}}
```

`page` is set for PDFs, `heading` for Markdown/DOCX sections. The text is read from the
file again, so a file changed since indexing is skipped and named in `warnings`.

A file in `files.list` (`{"total": 12, "files": [...]}`; use `offset` for the next page):

```json
{"id": 6, "path": "/Users/me/notes/offside_rule.txt", "name": "offside_rule.txt", "status": "indexed",
 "chunks": 1, "error": null, "size": 812, "modified_at": "2026-10-28T13:05:41+03:00"}
```

`status` is the index status: `indexed`, `pending` (waiting or being processed) or
`failed` (`error` says why, e.g. an encrypted PDF). `size` and `modified_at` are read from
the disk and are `null` if the file is gone.

A focus span (`activity.recent`, `activity.span`):

```json
{"id": 12, "platform": "macos", "app_name": "Preview", "app_id": "com.apple.Preview",
 "window_title": "report.pdf – Page 3 of 12", "document_path": "/Users/me/report.pdf",
 "started_at": "2026-10-28T13:31:05+03:00", "ended_at": "2026-10-28T13:38:17+03:00",
 "duration_seconds": 432, "end_reason": "switch", "kind": "active", "file_id": 7}
```

`kind` is `active` (input at least every 5 minutes) or `idle`: no input for 5 minutes,
in the same window, so reading or away (the computer cannot tell). An idle span ends with
`resume` when input comes back; the next active span starts at that moment. Rules:
[backend/activity/desktop/README.md](../activity/desktop/README.md).

A file event (`files.recent`, `file.event`):

```json
{"id": 3, "occurred_at": "2026-10-28T16:17:17+03:00", "status": "moved",
 "path": "/Users/me/notes/new.md", "old_path": "/Users/me/notes/old.md", "file_id": 6, "error": null}
```

`status` is `indexed` (new or changed), `moved`, `deleted` or `failed`. Unchanged files
(checked at every start) and transient states are not stored.

A media span (`media.recent`, `media.span`): one stretch of a track playing, in the
background or not.

```json
{"id": 9, "platform": "macos", "app_name": "Spotify", "app_id": "com.spotify.client",
 "title": "Song", "artist": "Artist", "album": "Album", "track_id": "spotify:track:…",
 "started_at": "2026-10-29T16:20:05+03:00", "ended_at": "2026-10-29T16:23:41+03:00",
 "duration_seconds": 216, "end_reason": "track_change"}
```

`end_reason` is `track_change`, `pause`, `stop`, `quit`, `sleep` or `shutdown`. Rules:
[backend/activity/desktop/README.md](../activity/desktop/README.md).

Players only announce changes, so a track that was already playing when the backend
started is unknown (no span, empty `media.now`) until the player's next announcement.

## Events

| Event | When | Data |
| --- | --- | --- |
| `ready` | first message, the backend accepts requests | `protocol` (1), `pid`, `watching`, `tracking`, `media` |
| `file.event` | the watcher indexed, moved or deleted a file, or failed | the stored file event, plus `name` and `chunks` |
| `file.queued` | files were found and wait to be indexed (they are listed as `pending` right away; one event per batch) | `count` |
| `activity.span` | a focus span ended | the stored focus span |
| `media.playing` | a track starts playing (new track, play after pause, resume) | as in `media.now`; not stored, live display only |
| `media.span` | a media span ended | the stored media span |
| `browser.capture` | the browser extension sent a new or changed page or video | `resourceId`, `updated` (the item now holds this capture); read it with `browser.recent` |
| `contexts.updated` | a run changed segments or contexts, or the user edited one | the run's counts (as `contexts.refresh` returns), or `edit` (the edit's name); read the lists again |
| `reminders.updated` | a reminder, suggestion, or reminder setting changed | `action` (e.g. `create`, `update`, `complete`, `delete`, `accept`, `dismiss`, `import`, `settings`, `suggestions.created`) and optional `id`/`count` |
| `reminders.due` | active reminder(s) reached their `due_at` (or were overdue at startup) | `reminders` (list of due reminders) and `missed` (`true` at startup for overdue reminders, `false` for live due checks) |
| `insights.updated` | an insight card, feedback, saved note, or insight setting changed | `action` (`auto`, `refresh`, `feedback`, `dismiss`, `save`, `approve_web`, `settings`) and optional `id` |
| `fatal` | the backend could not start (e.g. the model is missing); the process exits with code 1 | `message` |

## Errors

| Code | Meaning |
| --- | --- |
| `parse_error` | the line is not JSON (`id` is `null`) |
| `invalid_request` | not an object, or `id`/`method` missing or of the wrong type |
| `invalid_params` | a parameter is missing or out of range |
| `unknown_method` | no such method |
| `unavailable` | the feature is off or not available here (e.g. tracking on Linux) |
| `busy` | too many requests waiting, or the backend is shutting down |
| `internal_error` | an unexpected failure; details are on stderr |

## Lifecycle

1. The app starts `python -m backend.server.main` in the project root, with stdin and
   stdout piped and stderr shown in its own log.
2. The backend loads the model, opens the database and sends `ready` (or `fatal`).
   The watcher's first scan runs in the background; requests are served meanwhile.
3. Requests and events flow until the app sends `shutdown` or closes stdin. SIGTERM
   stops it the same way. Either way the open focus span and pending file results are
   saved before the process exits.

## Stored history

The server records what it reports, in the same SQLite database as the index
(`my_database.db`, models in `backend/database/main.py`): file events in `file_events`,
focus spans in `desktop_activities` (`type` is `active` or `idle`), media spans in
`media_spans`. All writes go through `backend/activity/intake.py`, which stores times in UTC;
the protocol turns them back into local time. The segment builder fills `segments` and
`contexts` and links every row to its segment (`segment_id`, `context_id`, `assignment_*`); rows
that say nothing about the work are marked with an `assignment_reason` starting `noise:`. Stand-alone watcher events persist too.
Stand-alone trackers print observations.


Content keyword extraction remains the Hakan implementation. It preprocesses captured content,
ranks terms with bounded approximate TF-IDF statistics, caches keywords by content hash,
and adds them to the title before BGE. Read-only activity and context views reuse the cache.
The file-search BM25 index is separate from this activity enrichment.

When upgrading older Hakan databases, evidence-backed file-only or superseded segments are
retained as legacy history instead of deleted. Legacy segments are excluded from semantic
views and assistance. The files-out migration makes a database backup before detaching
automatic file events; explicit user decisions are preserved.
